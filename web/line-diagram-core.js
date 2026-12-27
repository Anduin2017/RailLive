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
  const match = /(\d+(?:\.\d+)?)/.exec(String(raw));
  return match ? Number(match[1]) : null;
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

// Extract passenger timetable stations from line.points and resolve monotonic km positions.
function extractLineStations(points) {
  if (!Array.isArray(points) || !points.length) return [];
  const seen = new Set();
  const raw = [];
  for (const pt of points) {
    const sid = pt?.stationId;
    if (!sid || isHexKid(sid) || seen.has(sid)) continue;
    seen.add(sid);
    raw.push({
      id: sid,
      name: pt.name || sid,
      rawKm: parseMileageKm(pt.mileage),
      section: pt.section || '',
      lon: Number.isFinite(pt.lon) ? pt.lon : null,
      lat: Number.isFinite(pt.lat) ? pt.lat : null
    });
  }
  if (!raw.length) return [];

  // Check if raw mileages are strictly increasing (non-resetting single section).
  const kmValues = raw.map(s => s.rawKm);
  let prevKnown = -Infinity;
  let monotonic = true;
  let knownCount = 0;
  for (const v of kmValues) {
    if (v != null) {
      knownCount++;
      if (v < prevKnown) monotonic = false;
      prevKnown = v;
    }
  }

  const kms = Array.from({length: raw.length}, () => 0);
  if (monotonic && knownCount >= 2) {
    // Interpolate missing mileages between known anchors.
    const anchors = [];
    for (let i = 0; i < raw.length; i++) {
      if (kmValues[i] != null) anchors.push(i);
    }
    const baseKm = kmValues[anchors[0]];
    for (const a of anchors) kms[a] = kmValues[a] - baseKm;
    // Before first anchor
    for (let i = anchors[0] - 1; i >= 0; i--) {
      const step = (raw[i].lon != null && raw[i + 1].lon != null)
        ? Math.max(2, haversineKm(raw[i].lon, raw[i].lat, raw[i + 1].lon, raw[i + 1].lat) * 1.15)
        : 12;
      kms[i] = kms[i + 1] - step;
    }
    if (kms[0] < 0) {
      const shift = -kms[0];
      for (let i = 0; i < kms.length; i++) kms[i] += shift;
    }
    // Between anchors
    for (let k = 0; k < anchors.length - 1; k++) {
      const a = anchors[k], b = anchors[k + 1];
      if (b - a <= 1) continue;
      const spanKm = kms[b] - kms[a];
      const weights = [];
      let totalW = 0;
      for (let i = a; i < b; i++) {
        const w = (raw[i].lon != null && raw[i + 1].lon != null)
          ? Math.max(0.5, haversineKm(raw[i].lon, raw[i].lat, raw[i + 1].lon, raw[i + 1].lat))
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
    // After last anchor
    for (let i = anchors[anchors.length - 1] + 1; i < raw.length; i++) {
      const step = (raw[i - 1].lon != null && raw[i].lon != null)
        ? Math.max(2, haversineKm(raw[i - 1].lon, raw[i - 1].lat, raw[i].lon, raw[i].lat) * 1.15)
        : 12;
      kms[i] = kms[i - 1] + step;
    }
  } else {
    // Accumulate Haversine * 1.15 (or 15 km step if coordinates unavailable).
    for (let i = 1; i < raw.length; i++) {
      const prev = raw[i - 1], cur = raw[i];
      let step = (prev.lon != null && cur.lon != null)
        ? Math.max(2, haversineKm(prev.lon, prev.lat, cur.lon, cur.lat) * 1.15)
        : 15;
      if (monotonic && kmValues[i] != null && kmValues[i - 1] != null && kmValues[i] > kmValues[i - 1]) {
        step = kmValues[i] - kmValues[i - 1];
      }
      kms[i] = kms[i - 1] + step;
    }
  }

  // Ensure strictly non-decreasing & non-zero total span if >= 2 stations.
  for (let i = 1; i < kms.length; i++) {
    if (kms[i] < kms[i - 1]) kms[i] = kms[i - 1];
  }

  return raw.map((s, idx) => ({
    idx,
    id: s.id,
    name: s.name,
    km: Math.round(kms[idx] * 10) / 10,
    hasMileage: s.rawKm != null && monotonic,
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
    hitTestDiagram
  };
}
