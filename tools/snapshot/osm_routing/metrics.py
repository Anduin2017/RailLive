"""Recompute catalog trip_metrics against OSM-routed geometries via train-motion.js."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
from typing import Dict, List, Tuple

from .geometry import ROOT, unpack_blob

_METRICS_NODE_SCRIPT = r"""
const fs = require('node:fs');
const readline = require('node:readline');
const vm = require('node:vm');
const {fromMapCoordinates} = require(process.argv[2]);
const env = {
  timetableSeconds: value => value ? value.split(':').reduce((n, x) => n * 60 + Number(x), 0) : null,
  hasPosition: stop => Number.isFinite(stop.lon) && Number.isFinite(stop.lat) && (!stop.coordinateQuality || stop.coordinateQuality === 'reference'),
  fromMapCoordinates,
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), env);
(async () => {
  for await (const row of readline.createInterface({input: process.stdin})) {
    const trip = JSON.parse(row);
    trip.matchedPath = env.matchTrainPath(trip);
    const model = env.makeTrainMotion(trip);
    if (!model || model.reason) {
      process.stdout.write(JSON.stringify([trip.id, []]) + '\n');
      continue;
    }
    const legMetrics = [];
    for (const [i, s] of trip.matchedPath.stops.entries()) {
      const next = trip.matchedPath.stops[i + 1];
      if (!next || next.arrival <= s.departure) continue;
      const mid = model.state((s.departure + next.arrival) / 2);
      if (!mid?.leg) continue;
      legMetrics.push([i, mid.leg.distance, mid.leg.peakKmh]);
    }
    process.stdout.write(JSON.stringify([trip.id, legMetrics]) + '\n');
  }
})();
"""


def _resolve_geo_js(motion_js: Path) -> Path:
    for candidate in (
        motion_js.with_name('geo.js'),
        ROOT / 'geo.js',
        ROOT / 'public/geo.js',
        ROOT / 'web/geo.js',
        Path(__file__).resolve().parents[3] / 'web/geo.js',
    ):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f'Missing geo.js alongside {motion_js}')


def _compute_metrics_batch(args):
    motion_js, geo_js, payload_lines = args
    proc = subprocess.run(
        ['node', '-e', _METRICS_NODE_SCRIPT, str(motion_js), str(geo_js)],
        input='\n'.join(payload_lines) + '\n',
        capture_output=True,
        text=True,
        check=True,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line]


def _build_osm_trip_metrics(
    trains_db: Path,
    region_db: Path,
    shape_outputs: dict,
    workers: int,
) -> List[Tuple[str, float, float, int]]:
    """Recompute catalog trip_metrics against OSM-routed geometries for exact browser parity."""
    motion_js = ROOT / 'train-motion.js'
    if not motion_js.is_file():
        return []
    geo_js = _resolve_geo_js(motion_js)
    from departure_paths import trip_first_days
    from line_live import indexed_profile
    from server import load_trip_stops, motion_lines
    from train_relations import timetable

    runs, _, _ = timetable()
    display_metrics: Dict[Tuple[str, int], Tuple[float, float]] = {}
    with closing(sqlite3.connect(region_db)) as rgdb:
        for trip, seq, start, end, blob in rgdb.execute('SELECT trip,seq,start,end,path FROM display_legs'):
            metres = unpack_blob(blob)[-1][0]
            duration = end - start
            ramp = min(60, duration / 4)
            display_metrics[(trip, seq)] = (metres, 3.6 * metres / (duration - ramp))

    payloads: List[str] = []
    with closing(sqlite3.connect(trains_db)) as tdb:
        tdb.row_factory = sqlite3.Row
        first_days = trip_first_days(tdb)
        for trip, (number, _, shape, _) in runs.items():
            if not shape or shape not in shape_outputs:
                continue
            coords, spans, legs = shape_outputs[shape]
            stops, _ = load_trip_stops(tdb, trip, number)
            if len(coords) < 2 or len(stops) < 2:
                continue
            _, _, anchors = indexed_profile(trip)
            rec = {
                'id': trip,
                'number': number,
                'firstDay': first_days.get(trip, ''),
                'geometry': coords,
                'trackSpans': spans,
                'inferredLegs': legs,
                'stops': stops,
                'motionLines': motion_lines(tdb, trip),
            }
            if len(anchors) == len(stops) and any(a is not None for a in anchors):
                rec['stopDistances'] = anchors
            payloads.append(json.dumps(rec, separators=(',', ':')))

    leg_metrics: Dict[Tuple[str, int], Tuple[float, float]] = {}
    if payloads:
        node_workers = max(1, min(8, workers))
        chunk_size = max(1, (len(payloads) + node_workers * 4 - 1) // (node_workers * 4))
        batches = [(motion_js, geo_js, payloads[i:i + chunk_size]) for i in range(0, len(payloads), chunk_size)]
        if node_workers > 1 and len(batches) > 1:
            with ProcessPoolExecutor(max_workers=node_workers) as ex:
                for batch_res in ex.map(_compute_metrics_batch, batches):
                    for tid, legs in batch_res:
                        for seq, dist, peak in legs:
                            leg_metrics[(tid, seq)] = (dist, peak)
        else:
            for batch in batches:
                for tid, legs in _compute_metrics_batch(batch):
                    for seq, dist, peak in legs:
                        leg_metrics[(tid, seq)] = (dist, peak)

    leg_metrics.update(display_metrics)
    rows: List[Tuple[str, float, float, int]] = []
    for trip, (_, _, _, stops) in runs.items():
        legs = [leg_metrics.get((trip, seq)) for seq in range(len(stops) - 1)]
        if legs and all(legs):
            fastest = max(range(len(legs)), key=lambda seq: legs[seq][1])
            rows.append((trip, sum(distance for distance, _ in legs) / 1000.0, legs[fastest][1], fastest))
    return rows
