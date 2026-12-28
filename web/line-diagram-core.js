'use strict';

// Pure-frontend interactive Time-Distance Running Diagram (单线斜线运行图)
// Built directly from existing /api/line, /api/station, and /api/station-calendar records.

const DIAGRAM_ZOOM_PRESETS = [
  {id: 'all', label: '全天 24h', startSec: 0, endSec: 86400},
  {id: 'morning', label: '早高峰', startSec: 6 * 3600, endSec: 12 * 3600},
  {id: 'afternoon', label: '午后', startSec: 12 * 3600, endSec: 18 * 3600},
  {id: 'evening', label: '晚间', startSec: 18 * 3600, endSec: 24 * 3600}
];

function isHexKid(id) {
  return typeof id === 'string' && /^[0-9a-f]{32}$/.test(id);
}

function parseMileageKm(raw) {
  if (raw == null || raw === '') return null;
  // Strip thousands separators (e.g., GTFS "1,022km" -> 1022) before matching.
  const match = /(\d+(?:\.\d+)?)/.exec(String(raw).replace(/,/g, ''));
  return match ? Number(match[1]) : null;
}

let cachedMapDecoder = null;

function decodeMapPositionToWgs84(mapPos) {
  if (!Array.isArray(mapPos) || mapPos.length < 2) return null;
  const x = Number(mapPos[0]), y = Number(mapPos[1]);
  if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
  if (typeof fromMapCoordinates === 'function') return fromMapCoordinates(x, y);
  if (!cachedMapDecoder && typeof require === 'function') {
    try {
      const geo = require('./geo.js');
      if (typeof geo?.fromMapCoordinates === 'function') cachedMapDecoder = geo.fromMapCoordinates;
    } catch {}
  }
  return cachedMapDecoder ? cachedMapDecoder(x, y) : null;
}

function resolvePointCoords(pt) {
  if (Number.isFinite(pt?.lon) && Number.isFinite(pt?.lat)) return [pt.lon, pt.lat];
  const decoded = decodeMapPositionToWgs84(pt?.mapPosition);
  return decoded && Number.isFinite(decoded[0]) && Number.isFinite(decoded[1]) ? decoded : [null, null];
}

function haversineKm(lon1, lat1, lon2, lat2) {
  const rad = Math.PI / 180;
  const dLat = (lat2 - lat1) * rad;
  const dLon = (lon2 - lon1) * rad;
  const a = Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLon / 2) ** 2;
  return 6371.0088 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
}

function parseTimetableSec(raw) {
  const match = /^(\d+):([0-5]\d):([0-5]\d)$/.exec(raw ?? '');
  if (!match) return null;
  return Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3]);
}

function formatDiagramClock(sec, includeSeconds = false) {
  const clamped = Math.max(0, Math.min(86400, Math.round(sec)));
  const hh = Math.floor(clamped / 3600);
  const mm = Math.floor((clamped % 3600) / 60);
  const ss = clamped % 60;
  const base = `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
  return includeSeconds ? `${base}:${String(ss).padStart(2, '0')}` : base;
}

function shiftIsoDate(dateStr, deltaDays) {
  const baseMs = Date.parse(`${dateStr}T00:00:00Z`);
  if (!Number.isFinite(baseMs)) return dateStr;
  return new Date(baseMs + deltaDays * 86400000).toISOString().slice(0, 10);
}

function chooseTimeStep(spanSec) {
  if (spanSec <= 7200) return {major: 1800, minor: 300, showTenMin: true};
  if (spanSec <= 18000) return {major: 3600, minor: 600, showTenMin: true};
  if (spanSec <= 43200) return {major: 7200, minor: 1800, showTenMin: false};
  return {major: 7200, minor: 3600, showTenMin: false};
}

function coordStepKm(a, b, fallbackKm) {
  if (a.lon != null && a.lat != null && b.lon != null && b.lat != null) {
    return Math.max(2, haversineKm(a.lon, a.lat, b.lon, b.lat) * 1.15);
  }
  return fallbackKm;
}

// Find the longest non-decreasing anchor subsequence within a single mileage section.
// Rejects isolated source typos (e.g., 沪昆高速线 芷江 1149 km between 1415 and 1503)
// without discarding valid mileages on the rest of the line.
function selectMonotonicAnchors(known) {
  const m = known.length;
  if (m < 2) return known.map(item => item.idx);
  const dp = Array.from({length: m}, () => 1);
  const prev = Array.from({length: m}, () => -1);
  let bestEnd = 0;
  for (let i = 0; i < m; i++) {
    for (let j = 0; j < i; j++) {
      if (known[j].val <= known[i].val && dp[j] + 1 > dp[i]) {
        dp[i] = dp[j] + 1;
        prev[i] = j;
      }
    }
    if (dp[i] > dp[bestEnd]) bestEnd = i;
  }
  // Require the monotonic backbone to explain at least 60% of known mileages.
  if (dp[bestEnd] < Math.max(2, Math.ceil(m * 0.6))) return [];
  const kept = [];
  for (let cur = bestEnd; cur !== -1; cur = prev[cur]) kept.push(known[cur].idx);
  kept.reverse();
  return kept;
}

// Resolve monotonically increasing km coordinates for a single contiguous mileage section.
function resolveSectionKms(slice) {
  const n = slice.length;
  const kms = Array.from({length: n}, () => 0);
  const hasAnchor = Array.from({length: n}, () => false);
  if (n <= 1) {
    if (n === 1 && slice[0].rawKm != null) hasAnchor[0] = true;
    return {kms, hasAnchor};
  }

  // Gather known mileages and detect strictly/predominantly decreasing chains (e.g., 沈大线, 黔桂线).
  const rawKnown = [];
  for (let i = 0; i < n; i++) {
    if (slice[i].rawKm != null) rawKnown.push({idx: i, val: slice[i].rawKm});
  }
  let incPairs = 0, decPairs = 0;
  for (let i = 1; i < rawKnown.length; i++) {
    if (rawKnown[i].val > rawKnown[i - 1].val) incPairs++;
    else if (rawKnown[i].val < rawKnown[i - 1].val) decPairs++;
  }
  let normalized = rawKnown;
  if (decPairs > incPairs && rawKnown.length >= 2) {
    const maxVal = Math.max(...rawKnown.map(item => item.val));
    normalized = rawKnown.map(item => ({idx: item.idx, val: maxVal - item.val}));
  }

  const anchors = selectMonotonicAnchors(normalized);
  if (anchors.length >= 2) {
    const valByIdx = new Map(normalized.map(item => [item.idx, item.val]));
    const baseKm = valByIdx.get(anchors[0]);
    for (const a of anchors) {
      kms[a] = valByIdx.get(a) - baseKm;
      hasAnchor[a] = true;
    }
    // Extrapolate stations before the first anchor using real coordinates.
    for (let i = anchors[0] - 1; i >= 0; i--) {
      kms[i] = kms[i + 1] - coordStepKm(slice[i], slice[i + 1], 12);
    }
    if (kms[0] < 0) {
      const shift = -kms[0];
      for (let i = 0; i < n; i++) kms[i] += shift;
    }
    // Interpolate missing or outlier stations proportionally between anchors.
    for (let k = 0; k < anchors.length - 1; k++) {
      const a = anchors[k], b = anchors[k + 1];
      if (b - a <= 1) continue;
      const spanKm = kms[b] - kms[a];
      const weights = [];
      let totalW = 0;
      for (let i = a; i < b; i++) {
        const w = (slice[i].lon != null && slice[i + 1].lon != null)
          ? Math.max(0.5, haversineKm(slice[i].lon, slice[i].lat, slice[i + 1].lon, slice[i + 1].lat))
          : 1;
        weights.push(w);
        totalW += w;
      }
      let acc = 0;
      for (let i = a + 1; i < b; i++) {
        acc += weights[i - a - 1];
        kms[i] = kms[a] + (spanKm * acc) / totalW;
      }
    }
    // Extrapolate stations after the last anchor using real coordinates.
    for (let i = anchors[anchors.length - 1] + 1; i < n; i++) {
      kms[i] = kms[i - 1] + coordStepKm(slice[i - 1], slice[i], 12);
    }
  } else {
    // No reliable mileage table: accumulate coordinate Haversine * 1.15 (fallback 15 km only if coords absent).
    for (let i = 1; i < n; i++) {
      kms[i] = kms[i - 1] + coordStepKm(slice[i - 1], slice[i], 15);
    }
  }

  for (let i = 1; i < n; i++) {
    if (kms[i] < kms[i - 1]) kms[i] = kms[i - 1];
  }
  return {kms, hasAnchor};
}

// Extract passenger timetable stations from line.points and resolve monotonic km positions.
function extractLineStations(points) {
  if (!Array.isArray(points) || !points.length) return [];
  const seen = new Set();
  const raw = [];
  for (const pt of points) {
    const sid = pt?.stationId;
    if (!sid || isHexKid(sid) || seen.has(sid)) continue;
    seen.add(sid);
    const [lon, lat] = resolvePointCoords(pt);
    raw.push({
      id: sid,
      name: pt.name || sid,
      rawKm: parseMileageKm(pt.mileage),
      section: pt.section || '',
      lon,
      lat
    });
  }
  if (!raw.length) return [];

  // Split into contiguous section runs whenever pt.section changes (e.g., 京哈高速线 京沈段 -> 沈哈段
  // where mileage resets to 0 km at the section boundary).
  const ranges = [];
  let start = 0;
  for (let i = 1; i < raw.length; i++) {
    if (raw[i].section !== raw[i - 1].section) {
      ranges.push([start, i]);
      start = i;
    }
  }
  ranges.push([start, raw.length]);

  const kms = Array.from({length: raw.length}, () => 0);
  const hasAnchor = Array.from({length: raw.length}, () => false);
  let offsetKm = 0;
  for (let r = 0; r < ranges.length; r++) {
    const [a, b] = ranges[r];
    if (r > 0) {
      offsetKm = kms[a - 1] + coordStepKm(raw[a - 1], raw[a], 10);
    }
    const resolved = resolveSectionKms(raw.slice(a, b));
    for (let i = a; i < b; i++) {
      kms[i] = offsetKm + resolved.kms[i - a];
      hasAnchor[i] = resolved.hasAnchor[i - a];
    }
  }

  return raw.map((s, idx) => ({
    idx,
    id: s.id,
    name: s.name,
    km: Math.round(kms[idx] * 10) / 10,
    hasMileage: hasAnchor[idx],
    lon: s.lon,
    lat: s.lat
  }));
}

// Clip a single time-distance segment [(t0, km0) -> (t1, km1)] to [0, 86400].
function clipSegmentToDay(t0, km0, t1, km1) {
  if (t1 < 0 || t0 > 86400) return null;
  if (t0 === t1) {
    if (t0 < 0 || t0 > 86400) return null;
    return {t0, km0, t1, km1};
  }
  let a = t0, ka = km0, b = t1, kb = km1;
  if (a < 0) {
    const f = (0 - a) / (b - a);
    a = 0;
    ka = ka + (kb - ka) * f;
  }
  if (b > 86400) {
    const f = (86400 - a) / (b - a);
    b = 86400;
    kb = ka + (kb - ka) * f;
  }
  return {t0: a, km0: ka, t1: b, km1: kb};
}

function defaultDiagramClassFilter(railType, stats) {
  if (railType === '高速铁路' && stats.fast > 0) return 'fast';
  if (railType === '普速铁路' && stats.conv > 0 && stats.fast > 0) return 'conv';
  return 'all';
}

function classifyFast(number, dateStr, fastCheckFn) {
  if (typeof fastCheckFn === 'function') return Boolean(fastCheckFn(number, dateStr));
  if (typeof isFastTrainNumber === 'function') return Boolean(isFastTrainNumber(number, dateStr));
  return /^[GDC]/i.test(number || '');
}

// Assemble single-day running diagram chains from station records & active services per day offset.
function buildDiagramTrains({stations, stationRecords, activeServicesByOffset, dateStr, railType = '', fastCheckFn = null, excludedLegs = null}) {
  if (!stations?.length) {
    return {stations: [], totalKm: 0, trains: [], stats: {total: 0, down: 0, up: 0, fast: 0, conv: 0}, defaultFilter: 'all'};
  }
  let excludedSet = null;
  if (excludedLegs && typeof excludedLegs === 'object') {
    excludedSet = new Set();
    for (const [tripId, seqs] of Object.entries(excludedLegs)) {
      if (!Array.isArray(seqs)) continue;
      for (const seq of seqs) excludedSet.add(`${tripId}|${seq}`);
    }
    if (!excludedSet.size) excludedSet = null;
  }
  const activeStations = stations.filter(s => {
    const rec = stationRecords.get(s.id);
    return rec && Array.isArray(rec.trains) && rec.trains.length > 0;
  });
  const baseStations = activeStations.length >= 2 ? activeStations : stations;
  const kmOrigin = baseStations[0].km;
  const normStations = baseStations.map((s, idx) => ({
    ...s,
    idx,
    km: Math.round((s.km - kmOrigin) * 10) / 10
  }));
  const totalKm = Math.max(1, normStations[normStations.length - 1].km);

  // Collect calls per (tripId, dayOffset) across offsets [0, -1, -2] for seamless overnight wrapping.
  const offsets = [0, -1, -2];
  const byRun = new Map();
  for (const st of normStations) {
    const rec = stationRecords.get(st.id);
    if (!rec?.trains?.length) continue;
    for (const tr of rec.trains) {
      const arr = parseTimetableSec(tr.arrival);
      const dep = parseTimetableSec(tr.departure);
      if (arr === null && dep === null) continue;
      for (const offset of offsets) {
        const svcSet = activeServicesByOffset.get(offset);
        if (!svcSet || !svcSet.has(tr.service)) continue;
        const shift = offset * 86400;
        const sArr = arr != null ? arr + shift : null;
        const sDep = dep != null ? dep + shift : null;
        const minT = sArr != null ? sArr : sDep;
        const maxT = sDep != null ? sDep : sArr;
        if (maxT < -14400 || minT > 100800) continue;
        const runKey = `${tr.id}|${offset}`;
        let bucket = byRun.get(runKey);
        if (!bucket) {
          bucket = {
            id: tr.id,
            offset,
            serviceDate: shiftIsoDate(dateStr, offset),
            origin: tr.origin || '',
            destination: tr.destination || '',
            calls: []
          };
          byRun.set(runKey, bucket);
        }
        bucket.calls.push({
          stIdx: st.idx,
          stName: st.name,
          km: st.km,
          seq: tr.sequence,
          number: tr.number || '',
          arr: sArr,
          dep: sDep
        });
      }
    }
  }

  const trains = [];
  for (const run of byRun.values()) {
    if (run.calls.length < 2) continue;
    run.calls.sort((a, b) => a.seq - b.seq);

    // Split into contiguous on-line directional chains with strict seq===1 & physical speed sanity.
    const chains = [];
    let current = null;
    for (let i = 0; i < run.calls.length - 1; i++) {
      const a = run.calls[i], b = run.calls[i + 1];
      if (b.seq - a.seq !== 1 || b.stIdx === a.stIdx || (excludedSet && excludedSet.has(`${run.id}|${a.seq}`))) {
        current = null;
        continue;
      }
      const tStart = a.dep != null ? a.dep : a.arr;
      const tEnd = b.arr != null ? b.arr : b.dep;
      if (tStart == null || tEnd == null || tEnd <= tStart) {
        current = null;
        continue;
      }
      const kmSpan = Math.abs(b.km - a.km);
      const dtH = (tEnd - tStart) / 3600;
      const avgKmh = kmSpan / dtH;
      if (kmSpan >= 10 && (avgKmh > 395 || avgKmh < 8)) {
        current = null;
        continue;
      }
      const dir = b.stIdx > a.stIdx ? 1 : -1;
      if (!current || current.dir !== dir || current.calls[current.calls.length - 1] !== a) {
        current = {dir, calls: [a, b]};
        chains.push(current);
      } else {
        current.calls.push(b);
      }
    }

    for (let cIdx = 0; cIdx < chains.length; cIdx++) {
      const chain = chains[cIdx];
      const segments = [];
      const stops = [];
      let totalRunKm = 0;
      let totalRunSec = 0;
      const numbers = [];
      for (let j = 0; j < chain.calls.length; j++) {
        const call = chain.calls[j];
        if (call.number && !numbers.includes(call.number)) numbers.push(call.number);
        // Station dwell bar if both arrival & departure are present and within [0, 86400].
        if (j > 0 && j < chain.calls.length - 1 && call.arr != null && call.dep != null && call.dep > call.arr) {
          const dwellClip = clipSegmentToDay(call.arr, call.km, call.dep, call.km);
          if (dwellClip) segments.push({...dwellClip, dwell: true});
        }
        const repTime = call.dep != null ? call.dep : call.arr;
        if (repTime >= 0 && repTime <= 86400) {
          stops.push({
            stIdx: call.stIdx,
            name: call.stName,
            km: call.km,
            arr: call.arr,
            dep: call.dep,
            number: call.number
          });
        }
        if (j < chain.calls.length - 1) {
          const next = chain.calls[j + 1];
          const t0 = call.dep != null ? call.dep : call.arr;
          const t1 = next.arr != null ? next.arr : next.dep;
          const clipped = clipSegmentToDay(t0, call.km, t1, next.km);
          if (clipped && clipped.t1 > clipped.t0) {
            segments.push({...clipped, dwell: false});
            totalRunKm += Math.abs(next.km - call.km);
            totalRunSec += (t1 - t0);
          }
        }
      }
      if (!segments.some(seg => !seg.dwell)) continue;
      const primaryNumber = numbers[0] || '';
      const displayNumber = numbers.join('/');
      const prefix = /^[A-Z]/i.test(primaryNumber) ? primaryNumber[0].toUpperCase() : '';
      const isFast = classifyFast(primaryNumber, run.serviceDate, fastCheckFn);
      let firstTime = Infinity, lastTime = -Infinity, minKm = Infinity, maxKm = -Infinity;
      for (const seg of segments) {
        if (seg.t0 < firstTime) firstTime = seg.t0;
        if (seg.t1 > lastTime) lastTime = seg.t1;
        const lo = Math.min(seg.km0, seg.km1), hi = Math.max(seg.km0, seg.km1);
        if (lo < minKm) minKm = lo;
        if (hi > maxKm) maxKm = hi;
      }
      trains.push({
        key: `${run.id}|${run.offset}|${cIdx}`,
        id: run.id,
        number: primaryNumber,
        displayNumber,
        prefix,
        isFast,
        dir: chain.dir,
        origin: run.origin,
        destination: run.destination,
        serviceDate: run.serviceDate,
        firstTime,
        lastTime,
        minKm,
        maxKm,
        stopCount: chain.calls.length,
        avgKmh: totalRunSec > 0 ? Math.round((totalRunKm / (totalRunSec / 3600))) : 0,
        segments,
        stops
      });
    }
  }

  trains.sort((a, b) => a.firstTime - b.firstTime || a.displayNumber.localeCompare(b.displayNumber));
  let down = 0, up = 0, fast = 0, conv = 0;
  for (const tr of trains) {
    if (tr.dir > 0) down++; else up++;
    if (tr.isFast) fast++; else conv++;
  }
  const stats = {total: trains.length, down, up, fast, conv};
  return {
    stations: normStations,
    totalKm,
    trains,
    stats,
    defaultFilter: defaultDiagramClassFilter(railType, stats)
  };
}

// Pure geometric hit-test in viewport pixel coordinates (returns closest train within maxPx).
function hitTestDiagram(trains, queryPxX, queryPxY, xOfTime, yOfKm, maxPx = 9) {
  const maxSq = maxPx * maxPx;
  let best = null;
  let bestSq = maxSq;
  for (const tr of trains) {
    for (const seg of tr.segments) {
      const x0 = xOfTime(seg.t0), y0 = yOfKm(seg.km0);
      const x1 = xOfTime(seg.t1), y1 = yOfKm(seg.km1);
      if (queryPxX < Math.min(x0, x1) - maxPx || queryPxX > Math.max(x0, x1) + maxPx ||
          queryPxY < Math.min(y0, y1) - maxPx || queryPxY > Math.max(y0, y1) + maxPx) continue;
      const dx = x1 - x0, dy = y1 - y0;
      const lenSq = dx * dx + dy * dy;
      const f = lenSq > 1e-6 ? Math.max(0, Math.min(1, ((queryPxX - x0) * dx + (queryPxY - y0) * dy) / lenSq)) : 0;
      const rx = x0 + f * dx - queryPxX;
      const ry = y0 + f * dy - queryPxY;
      const dSq = rx * rx + ry * ry;
      if (dSq < bestSq) {
        bestSq = dSq;
        best = tr;
      }
    }
  }
  return best;
}


// Rank canonical railway lines traversed by a trip using its matched 2m path & motionLines.
// Returns up to maxLines entries sorted by matched distance: [{name, km, startAt, endAt}].
function extractTripDiagramLines(trip, motionSectionsFn = null, maxLines = 4) {
  const candidates = trip?.motionLines;
  if (!Array.isArray(candidates) || !candidates.length) return [];
  const resolveSections = typeof motionSectionsFn === 'function'
    ? motionSectionsFn
    : (typeof motionSections === 'function' ? motionSections : null);

  const byName = new Map();
  if (resolveSections && trip.matchedPath?.path) {
    const sections = resolveSections(trip.matchedPath.path, candidates) || [];
    for (const sec of sections) {
      const name = sec?.line?.name;
      if (!name) continue;
      const spanM = Math.max(0, (sec.end - sec.start) * (sec.ratio || 1));
      if (!(spanM > 0)) continue;
      let agg = byName.get(name);
      if (!agg) {
        agg = {name, meters: 0, startAt: sec.start, endAt: sec.end, intervals: []};
        byName.set(name, agg);
      }
      agg.meters += spanM;
      agg.intervals.push([sec.start, sec.end]);
      if (sec.start < agg.startAt) agg.startAt = sec.start;
      if (sec.end > agg.endAt) agg.endAt = sec.end;
    }
  }

  function mergeIntervals(intervals) {
    if (!intervals.length) return [];
    const sorted = [...intervals].sort((a, b) => a[0] - b[0]);
    const merged = [[sorted[0][0], sorted[0][1]]];
    for (let i = 1; i < sorted.length; i++) {
      const last = merged[merged.length - 1];
      if (sorted[i][0] <= last[1]) last[1] = Math.max(last[1], sorted[i][1]);
      else merged.push([sorted[i][0], sorted[i][1]]);
    }
    return merged;
  }

  function uncoveredMeters(intervals, covered) {
    let total = 0;
    for (const [s, e] of intervals) {
      let cur = s;
      for (const [cs, ce] of covered) {
        if (ce <= cur) continue;
        if (cs >= e) break;
        if (cs > cur) total += cs - cur;
        cur = Math.max(cur, ce);
        if (cur >= e) break;
      }
      if (cur < e) total += e - cur;
    }
    return total;
  }

  let ranked = [...byName.values()]
    .map(item => ({
      name: item.name,
      km: Math.round((item.meters / 1000) * 10) / 10,
      startAt: item.startAt,
      endAt: item.endAt,
      intervals: mergeIntervals(item.intervals)
    }))
    .sort((a, b) => b.km - a.km || a.startAt - b.startAt);

  if (ranked.length > 1) {
    const topKm = ranked[0].km;
    const minKm = topKm >= 20 ? 5 : 2;
    const kept = [];
    let covered = [];
    for (const item of ranked) {
      if (item.km < minKm) continue;
      if (kept.length > 0) {
        const newM = uncoveredMeters(item.intervals, covered);
        // Prune parallel/shared-corridor overlaps (e.g. 石济客专线's 德州东-济南西 segment inside 京沪高速线).
        if (newM < Math.max(12000, item.km * 1000 * 0.2)) continue;
      }
      kept.push({name: item.name, km: item.km, startAt: item.startAt, endAt: item.endAt});
      covered = mergeIntervals(covered.concat(item.intervals));
    }
    ranked = kept;
  } else if (ranked.length === 1) {
    ranked = ranked[0].km >= 1
      ? [{name: ranked[0].name, km: ranked[0].km, startAt: ranked[0].startAt, endAt: ranked[0].endAt}]
      : [];
  }

  // Fallback for geometry-less or inferred trips: match trip stops against motionLines stations.
  if (!ranked.length && Array.isArray(trip.stops) && trip.stops.length >= 2) {
    const stopCoords = trip.stops
      .filter(s => Number.isFinite(s?.lon) && Number.isFinite(s?.lat))
      .map(s => [s.lon, s.lat]);
    if (stopCoords.length >= 2) {
      const stopMatches = [];
      for (const ml of candidates) {
        if (!ml?.name || !Array.isArray(ml.points) || ml.points.length < 2) continue;
        let matchedStops = 0;
        let minKm = Infinity, maxKm = -Infinity;
        for (const [sLon, sLat] of stopCoords) {
          for (const pt of ml.points) {
            if (haversineKm(sLon, sLat, pt[0], pt[1]) <= 1.8) {
              matchedStops++;
              if (pt[2] < minKm) minKm = pt[2];
              if (pt[2] > maxKm) maxKm = pt[2];
              break;
            }
          }
        }
        if (matchedStops >= 2) {
          const spanKm = Number.isFinite(minKm) && Number.isFinite(maxKm) ? Math.max(0, maxKm - minKm) : 0;
          stopMatches.push({name: ml.name, km: Math.round(spanKm * 10) / 10, matchedStops, startAt: 0, endAt: 0});
        }
      }
      stopMatches.sort((a, b) => b.matchedStops - a.matchedStops || b.km - a.km);
      ranked = stopMatches.map(({name, km, startAt, endAt}) => ({name, km, startAt, endAt}));
    }
  }

  return ranked.slice(0, maxLines);
}

function pickDiagramFocusTrain(trains, focusTrip, targetDateStr) {
  if (!Array.isArray(trains) || !trains.length || !focusTrip) return null;
  const tripId = focusTrip.tripId || '';
  if (tripId) {
    const exactDay = trains.find(t => t.id === tripId && (!targetDateStr || t.serviceDate === targetDateStr));
    if (exactDay) return exactDay;
    const anyDay = trains.find(t => t.id === tripId);
    if (anyDay) return anyDay;
  }
  const numUpper = (focusTrip.trainNumber || '').trim().toUpperCase();
  if (numUpper) {
    const tokens = new Set(numUpper.split('/').filter(Boolean));
    const byNum = trains.find(t => {
      const disp = (t.displayNumber || '').toUpperCase();
      if (disp === numUpper) return true;
      return disp.split('/').some(tok => tokens.has(tok));
    });
    if (byNum) return byNum;
  }
  return null;
}

function computeFocusZoomWindow(train) {
  if (!train || !Number.isFinite(train.firstTime) || !Number.isFinite(train.lastTime)) {
    return {startSec: 0, endSec: 86400};
  }
  const runSpan = Math.max(0, train.lastTime - train.firstTime);
  if (runSpan >= 4 * 3600) {
    return {startSec: 0, endSec: 86400};
  }
  const targetSpan = 6 * 3600;
  const center = (train.firstTime + train.lastTime) / 2;
  const startSec = Math.round(Math.max(0, Math.min(86400 - targetSpan, center - targetSpan / 2)));
  return {startSec, endSec: startSec + targetSpan};
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    DIAGRAM_ZOOM_PRESETS,
    isHexKid,
    parseMileageKm,
    haversineKm,
    parseTimetableSec,
    formatDiagramClock,
    shiftIsoDate,
    chooseTimeStep,
    extractLineStations,
    clipSegmentToDay,
    defaultDiagramClassFilter,
    buildDiagramTrains,
    hitTestDiagram,
    extractTripDiagramLines,
    pickDiagramFocusTrain,
    computeFocusZoomWindow
  };
}
