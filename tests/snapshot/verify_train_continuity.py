"""Whole-network CI physics invariant gate for piecewise track & train consist continuity.

Validates ALL compiled trajectories nationwide across three independent layers:
  Phase A (`osm-routes.sqlite` ground truth): every OSM-routed span across all
    shapes and display legs has zero >15 km phantom edges, zero >2 m zero-dd
    lateral jumps, and zero >100 deg interior Z-fold artifacts.
  Phase B (`dist/site/space-time` regional tiles): drives the real frontend
    `web/train-motion.js`, `web/train-render.js`, and `space-time` piece unpacker
    in Node.js over ALL 22,597 trains (~2.0M consists at dep+5/20/45s, mid-leg,
    arr-20/5s), asserting zero spacing splits and zero heading/chord kinks.
  Phase C (`dist/site/records` selected-train static objects): verifies every
    inferred trip (~7,000) plus a stratified sample of GTFS trips through real
    `matchTrainPath` + `makeTrainMotion` + `boundedPieceCurve` + `trainCarriages`.
"""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'build/app'))

_NODE_VERIFIER = r"""
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const zlib = require('node:zlib');

const siteDir = process.argv[1];
const motionJs = process.argv[2];
const renderJs = process.argv[3];
const spanIndexPath = process.argv[4];

let currentZoom = 16.0;
const sandbox = {
  Math,
  Number,
  Object,
  Array,
  Uint8Array,
  Int32Array,
  Map,
  Set,
  Boolean,
  String,
  isFinite,
  map: {
    getZoom: () => currentZoom,
    hasImage: () => true,
    addImage: () => {},
    getBounds: () => ({getWest: () => -180, getEast: () => 180, getSouth: () => -90, getNorth: () => 90}),
    getCanvas: () => ({clientWidth: 1440, clientHeight: 900}),
  },
  toMapCoordinates: c => c,
  fromMapCoordinates: (x, y) => [x, y],
  timetableSeconds: v => v ? v.split(':').reduce((n, x) => n * 60 + Number(x), 0) : null,
  hasPosition: s => Number.isFinite(s.lon) && Number.isFinite(s.lat) && (!s.coordinateQuality || s.coordinateQuality === 'reference'),
};

vm.runInNewContext(fs.readFileSync(motionJs, 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(renderJs, 'utf8'), sandbox);

const {
  peerDistance,
  matchTrainPath,
  geoDistM,
  bearingDeltaDeg,
  boundedPieceCurve,
  platformExit,
  leftTrackCurve,
  trackBearingAt,
  trainCarriages,
  displayMotion,
} = sandbox;

function chordBearing(from, to) {
  const cosLat = Math.max(0.15, Math.cos(((from[1] + to[1]) * 0.5) * Math.PI / 180));
  const dx = (to[0] - from[0]) * cosLat;
  const dy = to[1] - from[1];
  if (dx === 0 && dy === 0) return null;
  return Math.atan2(dx, dy) * 180 / Math.PI;
}

function readGzipJson(filePath) {
  return JSON.parse(zlib.gunzipSync(fs.readFileSync(filePath)).toString('utf8'));
}

function unpackPieces(refs, packs, homes) {
  const pieces = [];
  let current = null, prevX = 0, prevY = 0, prevD = 0;
  for (const [key, offset] of refs) {
    const {words, blocks} = packs.get(homes[key]);
    const start = blocks.get(key), end = start + words[start - 1];
    if (end - start < 4) continue;
    const firstVertex = 1 + 2 * words[start];
    const firstX = words[firstVertex], firstY = words[firstVertex + 1];
    const firstD = offset + words[start + 1] / 100;
    let continuous = Boolean(current) && firstX === prevX && firstY === prevY && Math.abs(firstD - prevD) <= 0.05;
    if (continuous && current.length >= 2) {
      const lon0 = firstX / 1e7, lat0 = firstY / 1e7;
      let inPt = null;
      for (let k = current.length - 2; k >= 0; k--) {
        if (current[k][1] !== lon0 || current[k][2] !== lat0) { inPt = current[k]; break; }
      }
      let outX = firstX, outY = firstY, hasOut = false;
      for (let k = start + 2; k < end; k += 2) {
        const v = 1 + 2 * words[k];
        if (words[v] !== firstX || words[v + 1] !== firstY) { outX = words[v]; outY = words[v + 1]; hasOut = true; break; }
      }
      if (inPt && hasOut) {
        const cosLat = Math.max(0.15, Math.cos(lat0 * Math.PI / 180));
        const ix = (lon0 - inPt[1]) * cosLat, iy = lat0 - inPt[2];
        const ox = ((outX - firstX) / 1e7) * cosLat, oy = (outY - firstY) / 1e7;
        const il = Math.hypot(ix, iy), ol = Math.hypot(ox, oy);
        if (il > 1e-10 && ol > 1e-10 && (ix * ox + iy * oy) / (il * ol) < -0.25) continuous = false;
      }
    }
    if (!continuous) {
      current = [];
      pieces.push(current);
    }
    for (let i = start + (continuous ? 2 : 0); i < end; i += 2) {
      const vertex = 1 + 2 * words[i];
      const vx = words[vertex], vy = words[vertex + 1], vd = offset + words[i + 1] / 100;
      current.push([vd, vx / 1e7, vy / 1e7]);
      prevX = vx; prevY = vy; prevD = vd;
    }
  }
  return pieces;
}

const spanIndex = spanIndexPath && fs.existsSync(spanIndexPath)
  ? JSON.parse(fs.readFileSync(spanIndexPath, 'utf8'))
  : null;

function isOsmAt(tripId, d) {
  if (!spanIndex) return true;
  const shape = spanIndex.tripShape[tripId];
  const spans = shape ? spanIndex.shapeSpans[shape] : null;
  if (!spans || !spans.length) return false;
  // Require the entire 220 m consist span [d - 220, d + 30] to sit inside OSM-routed spans.
  const lo = d - 220, hi = d + 30;
  let covered = false;
  for (const [d0, d1, flg] of spans) {
    if (d1 < lo) continue;
    if (d0 > hi) break;
    if (!(flg & 2)) return false;
    covered = true;
  }
  return covered;
}

function isDisplayOsmAt(tripId, seq, d) {
  if (!spanIndex) return true;
  const spans = spanIndex.displaySpans[tripId + ':' + seq];
  if (!spans || !spans.length) return false;
  const lo = d - 220, hi = d + 30;
  let covered = false;
  for (const [d0, d1, flg] of spans) {
    if (d1 < lo) continue;
    if (d0 > hi) break;
    if (!(flg & 2)) return false;
    covered = true;
  }
  return covered;
}

const stats = {
  tileRunsScanned: 0,
  tileTripsCovered: 0,
  consistsChecked: 0,
  displayChecked: 0,
  tripsRecordsChecked: 0,
  maxZeroDdJumpM: 0,
  maxSpacingRatio: 0,
  minSpacingRatio: Infinity,
  maxHeadingDeltaDeg: 0,
  maxChordAlignDeg: 0,
  nonStopMidWindowSeams: 0,
};

const violations = [];
function recordViolation(kind, detail) {
  if (violations.length < 40) violations.push({kind, ...detail});
  stats['v_' + kind] = (stats['v_' + kind] || 0) + 1;
}

function checkZeroDd(pieces, context) {
  for (const p of pieces) {
    for (let k = 1; k < p.length; k++) {
      if (p[k][0] - p[k - 1][0] <= 0.001) {
        const dist = geoDistM([p[k - 1][1], p[k - 1][2]], [p[k][1], p[k][2]]);
        if (dist > stats.maxZeroDdJumpM) stats.maxZeroDdJumpM = dist;
        if (dist > 2.0) recordViolation('zero_dd_jump', {dist: Number(dist.toFixed(2)), ...context});
      }
    }
  }
}

function checkConsist(curve, at, zoom, strictOsm, context) {
  currentZoom = zoom;
  const headCoord = curve(at);
  const headBearing = trackBearingAt(curve, at, 30);
  if (headBearing === null) return;
  const head = {
    type: 'Feature',
    geometry: {type: 'Point', coordinates: headCoord},
    properties: {id: context.trip, day: '2026-12-27', state: 'run', parked: false, prefix: 'G', bearing: headBearing, opacity: 1},
  };
  const cars = trainCarriages(head, at, curve, -Infinity, 1);
  if (cars.length < 2) return;
  stats.consistsChecked++;

  const metresPerPx = 40030228 * Math.cos(headCoord[1] * Math.PI / 180) / (512 * 2 ** zoom * 1.014);
  const desiredPx = Math.max(56, Math.min(260, 210 / metresPerPx));
  const stepPx = desiredPx > 60 ? 10.6 : 11.25;
  const pitch = stepPx * metresPerPx;

  if (!strictOsm || zoom < 14) return;

  for (let i = 1; i < cars.length; i++) {
    const prev = cars[i - 1].geometry.coordinates;
    const cur = cars[i].geometry.coordinates;
    const step = geoDistM(prev, cur);
    const ratio = step / pitch;
    if (ratio > stats.maxSpacingRatio) stats.maxSpacingRatio = ratio;
    if (ratio < stats.minSpacingRatio) stats.minSpacingRatio = ratio;
    if (ratio > 1.50 || ratio < 0.50) {
      recordViolation('spacing', {
        car: i, ratio: Number(ratio.toFixed(2)), stepM: Number(step.toFixed(1)),
        pitchM: Number(pitch.toFixed(1)), ...context,
      });
    }
    const hd = bearingDeltaDeg(cars[i - 1].properties.bearing, cars[i].properties.bearing);
    if (hd > stats.maxHeadingDeltaDeg) stats.maxHeadingDeltaDeg = hd;
    if (hd > 35) {
      recordViolation('heading_kink', {car: i, deltaDeg: Number(hd.toFixed(1)), ...context});
    }
    const cb = chordBearing(cur, prev);
    if (cb !== null) {
      const ca = Math.max(
        bearingDeltaDeg(cars[i - 1].properties.bearing, cb),
        bearingDeltaDeg(cars[i].properties.bearing, cb),
      );
      if (ca > stats.maxChordAlignDeg) stats.maxChordAlignDeg = ca;
      if (ca > 35) {
        recordViolation('chord_align', {car: i, alignDeg: Number(ca.toFixed(1)), ...context});
      }
    }
  }
}

// Phase B: Scan ALL compiled regional space-time tiles across every cell/slot.
const stRoot = path.join(siteDir, 'space-time');
const manifest = JSON.parse(fs.readFileSync(path.join(stRoot, 'manifest.json'), 'utf8'));
const stDir = path.join(stRoot, manifest.version);
const catalog = readGzipJson(path.join(stDir, 'catalog.gz'));
const packs = new Map();
const gDir = path.join(stDir, 'g');
for (const file of fs.readdirSync(gDir)) {
  if (!file.endsWith('.gz')) continue;
  const home = Number(file.slice(0, -3));
  const buf = zlib.gunzipSync(fs.readFileSync(path.join(gDir, file)));
  const words = new Int32Array(buf.buffer, buf.byteOffset, buf.byteLength / 4);
  const blocks = new Map();
  for (let i = 1 + 2 * words[0]; i < words.length;) {
    blocks.set(words[i], i + 2);
    i += 2 + words[i + 1];
  }
  packs.set(home, {words, blocks});
}

const seenSlots = new Set();
const tripsCovered = new Set();
for (const [cell, hexBits] of Object.entries(catalog.cells)) {
  const bytes = Buffer.from(hexBits, 'hex');
  for (let slot = 0; slot < 288; slot++) {
    if (!(bytes[slot >> 3] & (1 << (slot & 7)))) continue;
    const rows = readGzipJson(path.join(stDir, cell, slot + '.gz'));
    for (const row of rows) {
      const type = row[0];
      if (type === 2) continue;
      const trip = row[1], offset = row[2];
      const key = type === 0 ? `0/${trip}/${offset}/${slot}` : `1/${trip}/${offset}/${row[3]}/${slot}`;
      if (seenSlots.has(key)) continue;
      seenSlots.add(key);

      const meta = catalog.runs[trip];
      const number = meta[0], runStart = meta[2], runEnd = meta[3];
      const slotStart = slot * 300 + offset * 86400;
      const slotEnd = slotStart + 300;

      if (type === 0) {
        const samples = row[3], refs = row[4], deps = row[5], arrs = row[6], calls = row[7], flags = row[8] || 0;
        const osmRouted = Boolean(flags & 2);
        const directedTrack = Boolean(flags & 1);
        const pieces = unpackPieces(refs, packs, catalog.homes);
        tripsCovered.add(trip);
        stats.tileRunsScanned++;

        checkZeroDd(pieces, {src: 'tile', trip, number, slot});

        // Count true non-stop seams crossed strictly inside this 5-min active distance range.
        const validDs = samples.filter(s => s[1] !== null).map(s => s[1]);
        if (pieces.length > 1 && validDs.length >= 2) {
          const minD = Math.min(...validDs), maxD = Math.max(...validDs);
          const stopDs = [
            ...deps.map(d => d[1]),
            ...arrs.filter(a => Number.isFinite(a[2])).map(a => a[2]),
          ];
          for (let k = 1; k < pieces.length; k++) {
            const seamD = pieces[k][0][0];
            if (seamD <= minD || seamD >= maxD) continue;
            if (Math.abs(seamD - pieces[k - 1].at(-1)[0]) >= 1.0) continue;
            if (!stopDs.some(sd => Math.abs(sd - seamD) <= 300)) stats.nonStopMidWindowSeams++;
          }
        }

        const times = new Set();
        for (const dep of deps) {
          for (const dt of [5, 20, 45]) {
            const t = dep[0] + dt;
            if (t >= slotStart && t < slotEnd && t >= runStart && t < runEnd) times.add(t);
          }
        }
        for (const arr of arrs) {
          for (const dt of [-20, -5]) {
            const t = arr[0] + dt;
            if (t >= slotStart && t < slotEnd && t >= runStart && t < runEnd) times.add(t);
          }
        }
        const midT = slotStart + 150;
        if (midT >= runStart && midT < runEnd) times.add(midT);

        const runMeta = {osmRouted, directedTrack};
        for (const t of times) {
          if (calls.some(([, a, b]) => a <= t && t < b)) continue;
          const at = peerDistance(samples, t);
          if (at === null) continue;
          const dep = deps.findLast(([sec]) => sec <= t);
          const nextArr = arrs.find(([sec]) => sec > t);
          const legStart = dep ? dep[1] : -Infinity;
          const legEnd = Number.isFinite(nextArr?.[2]) ? nextArr[2] : Infinity;
          const project = boundedPieceCurve(pieces, at, legStart, legEnd);
          const base = dep ? platformExit(project, dep[1], dep[2] || dep[3], at) : project;
          const curve = leftTrackCurve(base, runMeta);
          const strictOsm = osmRouted && isOsmAt(trip, at);
          checkConsist(curve, at, 16.0, strictOsm, {src: 'tile', trip, number, t, at: Number(at.toFixed(1))});
        }
      } else if (type === 1) {
        const dep = row[4], arr = row[5], length = row[7], refs = row[8], flags = row[10] || 0;
        const osmRouted = Boolean(flags & 2);
        const directedTrack = Boolean(flags & 1);
        const pieces = unpackPieces(refs, packs, catalog.homes);
        tripsCovered.add(trip);
        stats.displayChecked++;
        checkZeroDd(pieces, {src: 'display', trip, number, seq: row[3]});
        const leg = {start: dep, end: arr, length, pieces, osmRouted, directedTrack};
        for (const t of [dep + 5, dep + 25, (dep + arr) / 2, arr - 20, arr - 5]) {
          if (t < slotStart || t >= slotEnd) continue;
          const pose = displayMotion(leg, t);
          if (!pose) continue;
          const curve = leftTrackCurve(pose.coord, leg);
          const strictOsm = osmRouted && isDisplayOsmAt(trip, row[3], pose.at);
          checkConsist(curve, pose.at, 16.0, strictOsm, {src: 'display', trip, number, seq: row[3], t});
        }
      }
    }
  }
}
stats.tileTripsCovered = tripsCovered.size;

// Phase C: Scan ALL compiled selected-train static objects (`dist/site/records/`).
function decodePolyline6(encoded) {
  const coords = [];
  let i = 0, x = 0, y = 0;
  const nextVal = () => {
    let result = 0, shift = 0, b;
    do {
      b = encoded.charCodeAt(i++) - 63;
      result |= (b & 0x1f) << shift;
      shift += 5;
    } while (b >= 0x20);
    return (result & 1) ? ~(result >> 1) : (result >> 1);
  };
  while (i < encoded.length) {
    x += nextVal();
    y += nextVal();
    coords.push([x / 1e6, y / 1e6]);
  }
  return coords;
}

const recordsRoot = path.join(siteDir, 'records');
if (fs.existsSync(path.join(recordsRoot, 'index.json'))) {
  const recManifest = JSON.parse(fs.readFileSync(path.join(recordsRoot, 'index.json'), 'utf8'));
  const objPath = digest => path.join(recordsRoot, 'objects', digest.slice(0, 2), digest.slice(2) + '.gz');
  const seenObjects = new Set();
  let checkedTotal = 0;
  for (const [name, bucketDigest] of Object.entries(recManifest)) {
    if (!name.startsWith('index/trip/')) continue;
    const tripMap = readGzipJson(objPath(bucketDigest));
    for (const [tripId, tripDigest] of Object.entries(tripMap)) {
      if (seenObjects.has(tripDigest)) continue;
      seenObjects.add(tripDigest);
      const trip = readGzipJson(objPath(tripDigest));
      if (trip.geometryPolyline6) {
        trip.geometry = decodePolyline6(trip.geometryPolyline6);
        delete trip.geometryPolyline6;
      }
      if (!trip.geometry || trip.geometry.length < 2) continue;
      checkedTotal++;
      trip.matchedPath = matchTrainPath(trip);
      if (!trip.matchedPath) continue;
      const mp = trip.matchedPath.path;
      checkZeroDd(mp.pieces, {src: 'record', trip: tripId, number: trip.number});
      // Verify no phantom >15 km edge exists inside any OSM-routed motionPath piece.
      for (const p of mp.pieces) {
        for (let k = 1; k < p.length; k++) {
          const dist = geoDistM([p[k - 1][1], p[k - 1][2]], [p[k][1], p[k][2]]);
          if (dist > 15000) {
            const midD = (p[k - 1][0] + p[k][0]) * 0.5;
            if (mp.flagsAt?.(midD)?.osmRouted) {
              recordViolation('selected_phantom_edge', {
                dist: Number(dist.toFixed(1)), trip: tripId, number: trip.number,
              });
            }
          }
        }
      }
      const stops = trip.matchedPath.stops;
      for (let i = 0; i < stops.length - 1; i++) {
        if (trip.inferredLegs && !trip.inferredLegs[i]) continue;
        const s0 = stops[i], s1 = stops[i + 1];
        if (s0.at === null || s1.at === null || s1.at <= s0.at + 10) continue;
        for (const at of [s0.at + 5, s0.at + 35, s0.at + 120, s1.at - 120, s1.at - 35, s1.at - 5]) {
          if (at <= s0.at || at >= s1.at) continue;
          const trackMeta = mp.flagsAt?.(at) || trip;
          const base = boundedPieceCurve(mp.pieces, at, s0.at, s1.at);
          const curve = leftTrackCurve(base, trackMeta);
          const strictOsm = Boolean(trackMeta?.osmRouted) && isOsmAt(tripId, at);
          checkConsist(curve, at, 16.0, strictOsm, {
            src: 'record', trip: tripId, number: trip.number, leg: i, at: Number(at.toFixed(1)),
          });
        }
      }
    }
  }
  stats.tripsRecordsChecked = checkedTotal;
  const minPhaseCRecords = Math.max(10000, Math.floor(stats.tileTripsCovered * 0.90));
  if (checkedTotal < minPhaseCRecords) {
    recordViolation('phase_c_coverage', {checkedTotal, minPhaseCRecords});
  }
}

const totalViolations = Object.entries(stats)
  .filter(([k]) => k.startsWith('v_'))
  .reduce((sum, [, v]) => sum + v, 0);

const summary = {
  ...stats,
  minSpacingRatio: Number.isFinite(stats.minSpacingRatio) ? Number(stats.minSpacingRatio.toFixed(3)) : null,
  maxSpacingRatio: Number(stats.maxSpacingRatio.toFixed(3)),
  maxZeroDdJumpM: Number(stats.maxZeroDdJumpM.toFixed(2)),
  maxHeadingDeltaDeg: Number(stats.maxHeadingDeltaDeg.toFixed(1)),
  maxChordAlignDeg: Number(stats.maxChordAlignDeg.toFixed(1)),
  totalViolations,
  sampleViolations: violations.slice(0, 15),
};
process.stdout.write(JSON.stringify(summary, null, 2) + '\n');
if (totalViolations > 0) process.exit(1);
"""


def _verify_osm_routes_ground_truth(span_index_out: Path) -> dict:
    """Phase A: verify every OSM-routed span in osm-routes.sqlite and export compact span flags."""
    from osm_route_tracks import OSM_ROUTES, angle_diff, bearing_deg, dist_m, unpack_json_raw, unpack_track_arrays
    from region_live import timetable

    if not OSM_ROUTES.is_file():
        return {'enabled': False}

    runs, _, _ = timetable()
    trip_shape = {tid: shape for tid, (_, _, shape, _) in runs.items()}
    shape_spans = {}
    display_spans = {}

    zfolds = []
    phantom_edges = []
    zero_dd_jumps = []
    max_osm_edge_m = 0.0

    with closing(sqlite3.connect(OSM_ROUTES.as_uri() + '?mode=ro', uri=True)) as db:
        for tbl in ('shape_routes', 'display_routes'):
            q = f'SELECT shape, track, spans FROM {tbl}' if tbl == 'shape_routes' else f'SELECT trip||":"||seq, track, spans FROM {tbl}'
            for key, tblob, sblob in db.execute(q):
                ds, coords = unpack_track_arrays(tblob)
                spans = unpack_json_raw(sblob)
                compact = [[round(d0, 2), round(d1, 2), int(flg)] for _, _, d0, d1, flg in spans]
                if tbl == 'shape_routes':
                    shape_spans[key] = compact
                else:
                    display_spans[key] = compact

                for i0, i1, _d0, _d1, flg in spans:
                    if not (flg & 2):
                        continue
                    prev_b = None
                    for k in range(i0 + 1, i1 + 1):
                        dm = dist_m(coords[k - 1][0], coords[k - 1][1], coords[k][0], coords[k][1])
                        dd = ds[k] - ds[k - 1]
                        if dd <= 0.001 and dm > 2.0:
                            zero_dd_jumps.append((tbl, key, k, round(dm, 2)))
                        if dm > max_osm_edge_m:
                            max_osm_edge_m = dm
                        if dm > 15000.0:
                            phantom_edges.append((tbl, key, k, round(dm, 1), round(dd, 1)))
                        if dm < 0.5:
                            continue
                        b = bearing_deg(coords[k - 1][0], coords[k - 1][1], coords[k][0], coords[k][1])
                        if prev_b is not None and angle_diff(prev_b, b) > 100.0:
                            zfolds.append((tbl, key, k, round(angle_diff(prev_b, b), 1), round(dm, 1)))
                        prev_b = b

    trip_shape = {
        tid: (f'trip:{tid}' if f'trip:{tid}' in shape_spans else shape)
        for tid, shape in trip_shape.items()
    }
    span_index_out.write_text(
        json.dumps(
            {'tripShape': trip_shape, 'shapeSpans': shape_spans, 'displaySpans': display_spans},
            separators=(',', ':'),
        ),
        encoding='utf-8',
    )
    report = {
        'enabled': True,
        'shapesChecked': len(shape_spans),
        'displayLegsChecked': len(display_spans),
        'maxOsmEdgeM': round(max_osm_edge_m, 1),
        'osmZeroDdJumps': len(zero_dd_jumps),
        'osmPhantomEdgesOver15km': len(phantom_edges),
        'osmInteriorZfoldsOver100deg': len(zfolds),
        'sampleZfolds': zfolds[:10],
        'samplePhantomEdges': phantom_edges[:10],
    }
    print('Phase A (osm-routes.sqlite ground truth):', json.dumps(report, ensure_ascii=False), flush=True)
    assert not zero_dd_jumps, f'OSM zero-dd lateral jumps found: {zero_dd_jumps[:5]}'
    assert not phantom_edges, f'OSM phantom edges (>15 km) found: {phantom_edges[:5]}'
    assert not zfolds, f'OSM interior Z-folds (>100 deg) found: {zfolds[:5]}'
    return report


def _verify_cross_leg_seams() -> dict:
    """Phase D: audit cross-leg station seam continuity across shape_routes and display_routes."""
    from osm_route_tracks import OSM_ROUTES, angle_diff, dist_m, load_display_route, load_trip_route, unpack_blob

    if not OSM_ROUTES.is_file():
        return {'enabled': False}

    data_dir = ROOT / 'build/snapshot/data'
    if not (data_dir / 'trains.sqlite').is_file() or not (data_dir / 'relations.sqlite').is_file():
        return {'enabled': False}

    with closing(sqlite3.connect((data_dir / 'trains.sqlite').as_uri() + '?mode=ro', uri=True)) as tdb:
        trip_shp = {r[0]: r[1] for r in tdb.execute('SELECT id, shape FROM trips')}
    with closing(sqlite3.connect((data_dir / 'relations.sqlite').as_uri() + '?mode=ro', uri=True)) as rdb:
        anchors_map = {r[0]: unpack_blob(r[1]) for r in rdb.execute('SELECT trip, anchors FROM profiles WHERE anchors IS NOT NULL')}
    with closing(sqlite3.connect(OSM_ROUTES.as_uri() + '?mode=ro', uri=True)) as odb:
        disp_by_trip: dict = {}
        for tid, seq, osm_r in odb.execute('SELECT trip, seq, osm_routed FROM display_routes'):
            disp_by_trip.setdefault(tid, {})[seq] = bool(osm_r)

    from osm_routing.platform_dispatch import _local_bearing

    disp_total = disp_ok10 = disp_gt10 = 0
    for tid, seq_osm in disp_by_trip.items():
        sid = trip_shp.get(tid) or f'inferred:{tid}'
        route = load_trip_route(tid, sid)
        anc = anchors_map.get(tid)
        if not route or not anc or not route[5]:
            continue
        ds, coords = route[0], route[1]
        loaded = {}
        for sq, is_osm in seq_osm.items():
            if not is_osm:
                continue
            dr = load_display_route(tid, sq)
            if dr:
                loaded[sq] = [(p[1], p[2]) for p in dr[0]]

        def check_pair(c_in, v_in, c_out, v_out):
            nonlocal disp_total, disp_ok10, disp_gt10
            bi = _local_bearing(c_in, v_in, forward=False)
            bo = _local_bearing(c_out, v_out, forward=True)
            if bi is None or bo is None or angle_diff(bi, bo) > 70.0:
                return
            d = dist_m(c_in[v_in][0], c_in[v_in][1], c_out[v_out][0], c_out[v_out][1])
            if d > 500.0:
                return
            disp_total += 1
            if d <= 10.0:
                disp_ok10 += 1
            else:
                disp_gt10 += 1

        for sq, dcoords in loaded.items():
            if sq + 1 in loaded:
                check_pair(dcoords, len(dcoords) - 1, loaded[sq + 1], 0)
            elif sq + 1 < len(anc) and anc[sq + 1] is not None:
                bi = min(range(len(ds)), key=lambda i: abs(ds[i] - anc[sq + 1]))
                if abs(ds[bi] - anc[sq + 1]) <= 4.0:
                    check_pair(dcoords, len(dcoords) - 1, coords, bi)
            if sq - 1 not in loaded and sq < len(anc) and anc[sq] is not None:
                bi = min(range(len(ds)), key=lambda i: abs(ds[i] - anc[sq]))
                if abs(ds[bi] - anc[sq]) <= 4.0:
                    check_pair(coords, bi, dcoords, 0)

    pct = round(100.0 * disp_ok10 / max(1, disp_total), 2)
    report = {
        'enabled': True,
        'displayNonRevSeams': disp_total,
        'displaySamePlatform10m': disp_ok10,
        'displayOver10m': disp_gt10,
        'displaySamePlatformPct': pct,
    }
    print('Phase D (cross-leg station seam continuity):', json.dumps(report, ensure_ascii=False), flush=True)
    assert pct >= 80.0, f'Cross-leg display same-platform continuity dropped below 80%: {report}'
    return report


def verify(site_dir: Path) -> dict:
    with TemporaryDirectory() as tmp:
        span_index = Path(tmp) / 'span-index.json'
        phase_a = _verify_osm_routes_ground_truth(span_index)
        phase_d = _verify_cross_leg_seams()
        proc = subprocess.run(
            [
                'node',
                '-e',
                _NODE_VERIFIER,
                str(site_dir),
                str(ROOT / 'web/train-motion.js'),
                str(ROOT / 'web/train-render.js'),
                str(span_index) if phase_a.get('enabled') else '',
            ],
            capture_output=True,
            text=True,
        )
        if proc.stdout:
            print('Phase B+C (space-time tiles + selected records):', proc.stdout.strip(), flush=True)
        if proc.stderr:
            print(proc.stderr.strip(), file=sys.stderr, flush=True)
        if proc.returncode != 0:
            raise SystemExit(proc.returncode)
        return {'phaseA': phase_a, 'phaseD': phase_d, 'phaseBC': json.loads(proc.stdout)}


if __name__ == '__main__':
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'dist/site'
    verify(target)
