'use strict';

// Pure algorithms for Station-to-Station (A -> B) Direct Train Search & Multi-Corridor
// Comparison: pair query parsing, exact calendar-aware station intersection, representative
// trip sampling, A -> B sub-geometry slicing, and geographic corridor clustering.
// Exported via module.exports for Node unit testing; loaded before web/station-pair.js.

const PAIR_CORRIDOR_COLORS = [
  '#10b981', // emerald
  '#3b82f6', // azure
  '#f59e0b', // amber
  '#ec4899', // rose
  '#a855f7', // violet
  '#06b6d4'  // cyan
];

const PAIR_ARROW_RE = /\s*(?:→|->|=>|—>|--?>)\s*/;
const PAIR_ZH_TO_RE = /\s*(?:到|至)\s*/;
const PAIR_LOOSE_RE = /\s+(?:[-—–]\s+)?|\s*[-—–]\s*/;

function normalizeStationToken(raw) {
  const s = String(raw || '').trim().replace(/^["'「『]+|["'」』]+$/g, '');
  if (!s || s.length > 24) return '';
  return s;
}

function looksLikeTrainOrLineToken(token) {
  if (!token) return true;
  if (/^[a-z]?\d+(?:\/[a-z]?\d+)*$/i.test(token)) return true;
  if (/(?:高速线|客专线|客运专线|城际线|铁路|联络线|支线|环线|高铁|专线)$/.test(token)) return true;
  return false;
}

// Parse "上海虹桥 北京南", "南京南→成都东", "南京南到成都东", "VNP AOH", etc.
// Returns {fromRaw, toRaw, explicit, arrow} or null if the query is not a two-station pair.
function parseStationPairQuery(raw) {
  const text = String(raw || '').trim();
  if (!text || text.length < 3 || text.length > 60) return null;

  const arrowParts = text.split(PAIR_ARROW_RE).map(normalizeStationToken).filter(Boolean);
  if (arrowParts.length === 2 && text !== arrowParts[0] && arrowParts[0] !== arrowParts[1]) {
    if (!looksLikeTrainOrLineToken(arrowParts[0]) && !looksLikeTrainOrLineToken(arrowParts[1])) {
      return {fromRaw: arrowParts[0], toRaw: arrowParts[1], explicit: true, arrow: true};
    }
    return null;
  }

  const zhParts = text.split(PAIR_ZH_TO_RE).map(normalizeStationToken).filter(Boolean);
  if (zhParts.length === 2 && text !== zhParts[0] && zhParts[0] !== zhParts[1]) {
    if (!looksLikeTrainOrLineToken(zhParts[0]) && !looksLikeTrainOrLineToken(zhParts[1])) {
      return {fromRaw: zhParts[0], toRaw: zhParts[1], explicit: true, arrow: false};
    }
    return null;
  }

  const looseParts = text.split(PAIR_LOOSE_RE).map(normalizeStationToken).filter(Boolean);
  if (looseParts.length === 2 && looseParts[0] !== looseParts[1]) {
    if (!looksLikeTrainOrLineToken(looseParts[0]) && !looksLikeTrainOrLineToken(looseParts[1])) {
      return {fromRaw: looseParts[0], toRaw: looseParts[1], explicit: false, arrow: false};
    }
  }
  return null;
}

function parsePairClockSeconds(raw) {
  const m = /^(\d+):([0-5]\d):([0-5]\d)$/.exec(String(raw || ''));
  if (!m) return null;
  return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
}

function formatPairHHMM(sec) {
  if (!Number.isFinite(sec) || sec < 0) return '--:--';
  const daySec = ((Math.round(sec) % 86400) + 86400) % 86400;
  const h = Math.floor(daySec / 3600);
  const m = Math.floor((daySec % 3600) / 60);
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}

function formatPairDuration(sec) {
  if (!Number.isFinite(sec) || sec <= 0) return '—';
  const totalMin = Math.max(1, Math.round(sec / 60));
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  if (!h) return `${m}m`;
  return m ? `${h}h${String(m).padStart(2, '0')}m` : `${h}h`;
}

function shiftIsoDate(dateStr, deltaDays) {
  const baseMs = Date.parse(`${dateStr}T00:00:00Z`);
  if (!Number.isFinite(baseMs)) return dateStr;
  return new Date(baseMs + deltaDays * 86400000).toISOString().slice(0, 10);
}

function compactIsoDate(dateStr) {
  return String(dateStr || '').replace(/-/g, '');
}

function isPairFastTrain(number, serviceDate = '') {
  if (typeof isFastTrainNumber === 'function') {
    return isFastTrainNumber(number, serviceDate);
  }
  const lead = String(number || '').trim().toUpperCase()[0] || '';
  return lead === 'G' || lead === 'D' || lead === 'C' || lead === 'S';
}

// Evaluate whether a service runs on originServiceDate (YYYY-MM-DD), including
// post-horizon 28-day periodic projection when horizon metadata is available.
function buildPairCalendarMatcher(calendarData, horizon = null) {
  const calendars = calendarData?.calendars || {};
  const extendable = Boolean(
    horizon &&
    calendarData?.start <= horizon.windowStartCompact &&
    calendarData?.end >= horizon.horizonCompact
  );
  const recordedByService = new Map();
  const cycleByService = new Map();

  for (const [serviceId, raw] of Object.entries(calendars)) {
    const dates = raw ? raw.split(',').filter(Boolean) : [];
    const set = new Set(dates);
    recordedByService.set(serviceId, set);
    if (extendable) {
      const cycleSet = new Set();
      for (const compact of dates) {
        if (compact >= horizon.windowStartCompact && compact <= horizon.horizonCompact) {
          cycleSet.add(compact);
        }
      }
      cycleByService.set(serviceId, cycleSet);
    }
  }

  return function runsOn(serviceId, originDateStr) {
    const compact = compactIsoDate(originDateStr);
    if (!compact || !recordedByService.has(serviceId)) return {active: false, extended: false};
    if (!extendable || compact <= horizon.horizonCompact) {
      return {active: recordedByService.get(serviceId).has(compact), extended: false};
    }
    const targetMs = Date.parse(`${originDateStr}T00:00:00+08:00`);
    if (!Number.isFinite(targetMs)) return {active: false, extended: false};
    const projectedMs = horizon.projectMidnight(targetMs);
    const projectedCompact = new Date(projectedMs + 8 * 3600000).toISOString().slice(0, 10).replace(/-/g, '');
    return {active: Boolean(cycleByService.get(serviceId)?.has(projectedCompact)), extended: true};
  };
}

// Compute exact set intersection of direct trains from stationA to stationB on dateStr.
function intersectDirectStationTrains(stationA, stationB, calendarDataA, dateStr, horizon = null) {
  const trainsA = Array.isArray(stationA?.trains) ? stationA.trains : [];
  const trainsB = Array.isArray(stationB?.trains) ? stationB.trains : [];
  if (!trainsA.length || !trainsB.length) {
    return {trains: [], allCount: 0, usedFallbackAll: false, extended: false};
  }

  const byIdB = new Map();
  for (const tb of trainsB) {
    if (!tb?.id) continue;
    if (!byIdB.has(tb.id)) byIdB.set(tb.id, []);
    byIdB.get(tb.id).push(tb);
  }

  const runsOn = calendarDataA ? buildPairCalendarMatcher(calendarDataA, horizon) : null;
  const allMatches = [];
  const activeMatches = [];
  const seenKey = new Set();
  let anyExtended = false;

  for (const ta of trainsA) {
    if (!ta?.id || !ta.departure) continue;
    const listB = byIdB.get(ta.id);
    if (!listB) continue;
    const depSec = parsePairClockSeconds(ta.departure);
    if (depSec === null) continue;

    for (const tb of listB) {
      if (!(Number(ta.sequence) < Number(tb.sequence))) continue;
      const rawArr = tb.arrival || tb.departure;
      const arrSec = parsePairClockSeconds(rawArr);
      if (arrSec === null || arrSec <= depSec) continue;
      const durationSec = arrSec - depSec;
      if (durationSec > 96 * 3600) continue;

      const dedupKey = `${ta.id}|${ta.sequence}|${tb.sequence}`;
      if (seenKey.has(dedupKey)) continue;
      seenKey.add(dedupKey);

      const depDayOffset = Math.floor(depSec / 86400);
      const arrDayOffset = Math.floor(arrSec / 86400);
      const dayDelta = Math.max(0, arrDayOffset - depDayOffset);
      const originServiceDate = dateStr ? shiftIsoDate(dateStr, -depDayOffset) : '';
      const fast = isPairFastTrain(ta.number, originServiceDate || dateStr);
      const entry = {
        id: ta.id,
        number: ta.number,
        service: ta.service,
        origin: ta.origin || '',
        destination: ta.destination || '',
        seqA: Number(ta.sequence),
        seqB: Number(tb.sequence),
        stopSpan: Math.max(1, Number(tb.sequence) - Number(ta.sequence)),
        depSec,
        arrSec,
        depSecOfDay: ((depSec % 86400) + 86400) % 86400,
        durationSec,
        depClock: formatPairHHMM(depSec),
        arrClock: formatPairHHMM(arrSec),
        dayDelta,
        originServiceDate,
        fast,
        corridorId: null,
        distanceKm: null,
        intermediateCount: null
      };
      allMatches.push(entry);

      if (runsOn && originServiceDate) {
        const check = runsOn(ta.service, originServiceDate);
        if (check.active) {
          if (check.extended) anyExtended = true;
          activeMatches.push(entry);
        }
      }
    }
  }

  const sortByDep = (a, b) => a.depSecOfDay - b.depSecOfDay || a.durationSec - b.durationSec || a.number.localeCompare(b.number);
  allMatches.sort(sortByDep);
  activeMatches.sort(sortByDep);

  if (runsOn) {
    return {
      trains: activeMatches,
      allCount: allMatches.length,
      usedFallbackAll: false,
      extended: activeMatches.length > 0 && anyExtended
    };
  }
  return {trains: allMatches, allCount: allMatches.length, usedFallbackAll: true, extended: false};
}

// Pick representative trains to fetch /api/trip geometry for corridor discovery so even
// 60+ train corridors uncover every distinct physical route in ~1 second.
function selectRepresentativePairTrips(trains, maxTrips = 36) {
  if (!Array.isArray(trains) || !trains.length) return [];
  if (trains.length <= maxTrips) return [...trains];

  const picked = [];
  const seen = new Set();
  const add = tr => {
    if (!tr || seen.has(tr.id) || picked.length >= maxTrips) return;
    seen.add(tr.id);
    picked.push(tr);
  };

  // 1. Group by (trainPrefix, origin, destination) to capture distinct through corridors first.
  const buckets = new Map();
  for (const tr of trains) {
    const lead = String(tr.number || '')[0] || '#';
    const key = `${lead}|${tr.origin}|${tr.destination}`;
    if (!buckets.has(key)) buckets.set(key, []);
    buckets.get(key).push(tr);
  }
  const bucketList = [...buckets.values()].sort((a, b) => b.length - a.length);
  for (const list of bucketList) {
    const byDur = [...list].sort((a, b) => a.durationSec - b.durationSec);
    add(byDur[0]);
    if (byDur.length > 1) add(byDur[byDur.length - 1]);
  }

  // 2. Fill remaining budget uniformly across duration quantiles.
  const byDurAll = [...trains].sort((a, b) => a.durationSec - b.durationSec);
  const rem = maxTrips - picked.length;
  if (rem > 0) {
    for (let i = 0; i < rem; i++) {
      const idx = Math.min(byDurAll.length - 1, Math.round((i / Math.max(1, rem - 1)) * (byDurAll.length - 1)));
      add(byDurAll[idx]);
    }
    for (const tr of byDurAll) add(tr);
  }
  return picked;
}

function pairGeoDistKm(a, b) {
  const cosLat = Math.max(0.15, Math.cos(((a[1] + b[1]) * 0.5) * Math.PI / 180));
  return 111.32 * Math.hypot((b[0] - a[0]) * cosLat, b[1] - a[1]);
}

function cumulativeKm(coords) {
  const out = [0];
  for (let i = 1; i < coords.length; i++) {
    out.push(out[i - 1] + pairGeoDistKm(coords[i - 1], coords[i]));
  }
  return out;
}

function interpolateAtKm(coords, cum, targetKm) {
  const n = coords.length;
  if (!n) return null;
  if (targetKm <= cum[0]) return coords[0];
  if (targetKm >= cum[n - 1]) return coords[n - 1];
  let lo = 0, hi = n - 1;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >>> 1;
    if (cum[mid] <= targetKm) lo = mid;
    else hi = mid;
  }
  const seg = cum[hi] - cum[lo];
  const f = seg > 1e-9 ? (targetKm - cum[lo]) / seg : 0;
  return [
    coords[lo][0] + (coords[hi][0] - coords[lo][0]) * f,
    coords[lo][1] + (coords[hi][1] - coords[lo][1]) * f
  ];
}

function nearestCoordIndex(coords, target, startIdx = 0) {
  let bestIdx = startIdx;
  let bestDist = Infinity;
  for (let i = startIdx; i < coords.length; i++) {
    const d = pairGeoDistKm(coords[i], target);
    if (d < bestDist) {
      bestDist = d;
      bestIdx = i;
    }
  }
  return bestIdx;
}

function appendLegCoords(target, pts) {
  for (const pt of pts) {
    if (!Array.isArray(pt) || pt.length < 2 || !Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) continue;
    const prev = target[target.length - 1];
    if (prev && Math.abs(prev[0] - pt[0]) < 1e-6 && Math.abs(prev[1] - pt[1]) < 1e-6) continue;
    target.push([pt[0], pt[1]]);
  }
}

function tripNeedsDisplayLegs(trip, fromName, toName, fromId = '', toId = '', seqA = null, seqB = null) {
  const stops = Array.isArray(trip?.stops) ? trip.stops : [];
  if (!Array.isArray(trip?.inferredLegs) || stops.length < 2) return false;
  const matchStop = (stop, name, id) => Boolean(
    stop && ((id && stop.id && stop.id === id) || (name && stop.name === name))
  );
  let idxA = Number.isFinite(seqA) ? stops.findIndex(s => Number(s?.sequence) === seqA && matchStop(s, fromName, fromId)) : -1;
  if (idxA < 0) idxA = stops.findIndex(s => matchStop(s, fromName, fromId));
  if (idxA < 0) return false;
  let idxB = -1;
  if (Number.isFinite(seqB)) {
    for (let i = idxA + 1; i < stops.length; i++) {
      if (Number(stops[i]?.sequence) === seqB && matchStop(stops[i], toName, toId)) { idxB = i; break; }
    }
  }
  if (idxB < 0) {
    for (let i = idxA + 1; i < stops.length; i++) {
      if (matchStop(stops[i], toName, toId)) { idxB = i; break; }
    }
  }
  if (idxB < 0) return false;
  for (let seq = idxA; seq < idxB; seq++) {
    if (!trip.inferredLegs[seq]) return true;
  }
  return false;
}

function maxConsecutiveGapKm(coords) {
  let worst = 0;
  for (let i = 1; i < coords.length; i++) {
    const d = pairGeoDistKm(coords[i - 1], coords[i]);
    if (d > worst) worst = d;
  }
  return worst;
}

// Slice a trip's full geometry strictly to the A -> B segment.
// For trips with inferredLegs, stitches leg-by-leg using displayLegs overrides so missing
// legs never collapse into bogus straight-line chords or truncated partial stubs.
function sliceTripLegGeometry(trip, fromName, toName, fromId = '', toId = '', toMapFn = null, seqA = null, seqB = null) {
  const stops = Array.isArray(trip?.stops) ? trip.stops : [];
  const geom = Array.isArray(trip?.geometry) ? trip.geometry : [];
  if (stops.length < 2) return null;

  const matchStop = (stop, name, id) => Boolean(
    stop && ((id && stop.id && stop.id === id) || (name && stop.name === name))
  );
  let idxA = -1;
  if (Number.isFinite(seqA)) {
    idxA = stops.findIndex(s => Number(s?.sequence) === seqA && matchStop(s, fromName, fromId));
  }
  if (idxA < 0) idxA = stops.findIndex(s => matchStop(s, fromName, fromId));
  if (idxA < 0) return null;

  let idxB = -1;
  if (Number.isFinite(seqB)) {
    for (let i = idxA + 1; i < stops.length; i++) {
      if (Number(stops[i]?.sequence) === seqB && matchStop(stops[i], toName, toId)) {
        idxB = i;
        break;
      }
    }
  }
  if (idxB < 0) {
    for (let i = idxA + 1; i < stops.length; i++) {
      if (matchStop(stops[i], toName, toId)) {
        idxB = i;
        break;
      }
    }
  }
  if (idxB < 0) return null;

  const intermediateStops = stops.slice(idxA + 1, idxB).map(s => s.name).filter(Boolean);
  const stA = stops[idxA];
  const stB = stops[idxB];
  const hasEndpoints = Number.isFinite(stA?.lon) && Number.isFinite(stA?.lat)
    && Number.isFinite(stB?.lon) && Number.isFinite(stB?.lat);
  const straightKm = hasEndpoints ? pairGeoDistKm([stA.lon, stA.lat], [stB.lon, stB.lat]) : 0;

  let sliced = [];
  let distanceKm = null;

  if (Array.isArray(trip.inferredLegs) || Array.isArray(trip.displayLegs)) {
    const overrides = new Map((trip.displayLegs || []).map(leg => [leg.seq, leg]));
    let complete = true;
    for (let seq = idxA; seq < idxB; seq++) {
      const ov = overrides.get(seq);
      if (ov && Array.isArray(ov.path) && ov.path.length >= 2) {
        appendLegCoords(sliced, ov.path.map(([, x, y]) => [x, y]));
        continue;
      }
      const span = Array.isArray(trip.inferredLegs) ? trip.inferredLegs[seq] : null;
      if (Array.isArray(span) && span.length >= 2 && span[1] > span[0] && span[1] < geom.length) {
        appendLegCoords(sliced, geom.slice(span[0], span[1] + 1));
        continue;
      }
      complete = false;
      break;
    }
    if (!complete || sliced.length < 2) {
      return {coords: [], mapCoords: [], distanceKm: null, intermediateStops, osmRouted: Boolean(trip.osmRouted)};
    }
    const cumStitched = cumulativeKm(sliced);
    distanceKm = cumStitched[cumStitched.length - 1];
  } else {
    if (geom.length < 2) {
      return {coords: [], mapCoords: [], distanceKm: null, intermediateStops, osmRouted: Boolean(trip.osmRouted)};
    }
    const cum = cumulativeKm(geom);
    const totalKm = cum[cum.length - 1];
    let startKm = null;
    let endKm = null;

    if (Array.isArray(trip.stopDistances) && trip.stopDistances.length === stops.length) {
      const dA = trip.stopDistances[idxA];
      const dB = trip.stopDistances[idxB];
      if (Number.isFinite(dA) && Number.isFinite(dB) && dB > dA) {
        startKm = Math.max(0, Math.min(totalKm, dA / 1000));
        endKm = Math.max(startKm, Math.min(totalKm, dB / 1000));
      }
    }

    if ((startKm === null || endKm === null || endKm - startKm < 0.05) && hasEndpoints) {
      const iA = nearestCoordIndex(geom, [stA.lon, stA.lat], 0);
      const iB = nearestCoordIndex(geom, [stB.lon, stB.lat], iA);
      if (iB > iA) {
        startKm = cum[iA];
        endKm = cum[iB];
      }
    }

    if (startKm === null || endKm === null || endKm - startKm < 0.05) {
      return {coords: [], mapCoords: [], distanceKm: null, intermediateStops, osmRouted: Boolean(trip.osmRouted)};
    }

    const p0 = interpolateAtKm(geom, cum, startKm);
    if (p0) sliced.push(p0);
    for (let i = 0; i < geom.length; i++) {
      if (cum[i] > startKm && cum[i] < endKm) sliced.push(geom[i]);
    }
    const p1 = interpolateAtKm(geom, cum, endKm);
    if (p1) sliced.push(p1);
    distanceKm = endKm - startKm;
  }

  // Reject truncated partial stubs or broken unrouted straight-line chords across China.
  if (hasEndpoints && straightKm > 5) {
    const endTolKm = Math.max(15, straightKm * 0.08);
    if (
      pairGeoDistKm(sliced[0], [stA.lon, stA.lat]) > endTolKm ||
      pairGeoDistKm(sliced[sliced.length - 1], [stB.lon, stB.lat]) > endTolKm ||
      distanceKm < straightKm * 0.92
    ) {
      return {coords: [], mapCoords: [], distanceKm: null, intermediateStops, osmRouted: Boolean(trip.osmRouted)};
    }
  }
  const hasStraightGap = maxConsecutiveGapKm(sliced) > 45;
  if (hasStraightGap) {
    return {coords: [], mapCoords: [], distanceKm: null, intermediateStops, osmRouted: Boolean(trip.osmRouted)};
  }

  const convert = typeof toMapFn === 'function'
    ? toMapFn
    : (typeof toMapCoordinates === 'function' ? toMapCoordinates : p => p);
  const mapCoords = sliced.map(pt => convert(pt));

  return {
    coords: sliced,
    mapCoords,
    distanceKm: Math.round(distanceKm * 10) / 10,
    intermediateStops,
    osmRouted: Boolean(trip.osmRouted)
  };
}

function samplePolylineCheckpoints(coords, count = 9) {
  if (!Array.isArray(coords) || coords.length < 2) return [];
  const cum = cumulativeKm(coords);
  const total = cum[cum.length - 1];
  if (!(total > 0)) return [];
  const pts = [];
  for (let i = 1; i <= count; i++) {
    const frac = i / (count + 1);
    const pt = interpolateAtKm(coords, cum, total * frac);
    if (pt) pts.push(pt);
  }
  return pts;
}

function samplePolylineVertices(coords, maxPts = 64) {
  if (!Array.isArray(coords) || coords.length < 2) return [];
  if (coords.length <= maxPts) return coords;
  const out = [coords[0]];
  const step = (coords.length - 1) / (maxPts - 1);
  for (let i = 1; i < maxPts - 1; i++) {
    out.push(coords[Math.round(i * step)]);
  }
  out.push(coords[coords.length - 1]);
  return out;
}

function pointToSegmentDistKm(p, a, b) {
  const cosLat = Math.max(0.15, Math.cos(p[1] * Math.PI / 180));
  const px = p[0] * cosLat, py = p[1];
  const ax = a[0] * cosLat, ay = a[1];
  const bx = b[0] * cosLat, by = b[1];
  const dx = bx - ax, dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  const t = lenSq > 1e-12 ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / lenSq)) : 0;
  return 111.32 * Math.hypot(px - (ax + dx * t), py - (ay + dy * t));
}

function pointToPolylineDistKm(pt, poly) {
  let best = Infinity;
  for (let i = 1; i < poly.length; i++) {
    const d = pointToSegmentDistKm(pt, poly[i - 1], poly[i]);
    if (d < best) best = d;
  }
  return best;
}

// Symmetric transverse Hausdorff separation between two corridor polylines so minor
// longitudinal arc-length differences along the same railway never cause false splits.
function maxCheckpointSeparationKm(ptsA, polyB, ptsB = null, polyA = null) {
  if (!ptsA.length || !polyB.length) return Infinity;
  let worst = 0;
  if (polyB.length >= 2 && (!ptsB || polyA?.length >= 2)) {
    for (const pt of ptsA) {
      const d = pointToPolylineDistKm(pt, polyB);
      if (d > worst) worst = d;
    }
    if (ptsB && polyA) {
      for (const pt of ptsB) {
        const d = pointToPolylineDistKm(pt, polyA);
        if (d > worst) worst = d;
      }
    }
    return worst;
  }
  if (ptsA.length !== polyB.length) return Infinity;
  for (let i = 0; i < ptsA.length; i++) {
    const d = pairGeoDistKm(ptsA[i], polyB[i]);
    if (d > worst) worst = d;
  }
  return worst;
}

function pickCorridorViaLabel(cluster, otherClusters) {
  const stopCounts = new Map();
  for (const leg of cluster.legs) {
    const seen = new Set();
    for (const s of leg.intermediateStops || []) {
      if (seen.has(s)) continue;
      seen.add(s);
      stopCounts.set(s, (stopCounts.get(s) || 0) + 1);
    }
  }
  if (!stopCounts.size) return '一站直达';

  const otherStops = new Set();
  for (const other of otherClusters) {
    if (other === cluster) continue;
    for (const leg of other.legs) {
      for (const s of leg.intermediateStops || []) otherStops.add(s);
    }
  }

  const richLeg = [...cluster.legs].sort((a, b) => (b.intermediateStops?.length || 0) - (a.intermediateStops?.length || 0))[0];
  const ordered = richLeg?.intermediateStops || [...stopCounts.keys()];
  const uniqueOnly = ordered.filter(s => !otherStops.has(s));
  const pool = uniqueOnly.length ? uniqueOnly : ordered;

  const chosen = [];
  if (pool.length <= 3) {
    chosen.push(...pool);
  } else {
    const picks = [Math.floor(pool.length * 0.25), Math.floor(pool.length * 0.55), Math.floor(pool.length * 0.82)];
    for (const idx of picks) {
      const name = pool[Math.max(0, Math.min(pool.length - 1, idx))];
      if (name && !chosen.includes(name)) chosen.push(name);
    }
  }
  return chosen.length ? `经 ${chosen.join('·')}` : '直达径路';
}

// Cluster sliced A -> B train legs into distinct physical corridors.
function clusterCorridors(legs, maxSepKm = 12, maxLenRatioDiff = 0.18) {
  const valid = (legs || []).filter(l => Array.isArray(l?.coords) && l.coords.length >= 2 && Number.isFinite(l.distanceKm));
  if (!valid.length) return [];

  const ordered = [...valid].sort((a, b) =>
    Number(Boolean(b.osmRouted)) - Number(Boolean(a.osmRouted)) ||
    (b.coords?.length || 0) - (a.coords?.length || 0) ||
    (a.train?.durationSec || Infinity) - (b.train?.durationSec || Infinity)
  );

  const clusters = [];
  for (const leg of ordered) {
    const checkpoints = samplePolylineCheckpoints(leg.coords, 11);
    const poly = samplePolylineVertices(leg.coords, 64);
    if (!checkpoints.length || poly.length < 2) continue;

    let bestCluster = null;
    let bestSep = Infinity;
    for (const c of clusters) {
      const lenRatio = Math.abs(leg.distanceKm - c.distanceKm) / Math.max(1, Math.min(leg.distanceKm, c.distanceKm));
      if (lenRatio > maxLenRatioDiff) continue;
      const sep = maxCheckpointSeparationKm(checkpoints, c.poly, c.checkpoints, poly);
      if (sep <= maxSepKm && sep < bestSep) {
        bestSep = sep;
        bestCluster = c;
      }
    }

    if (bestCluster) {
      bestCluster.legs.push(leg);
      if (!bestCluster.rep.osmRouted && leg.osmRouted) {
        bestCluster.rep = leg;
        bestCluster.checkpoints = checkpoints;
        bestCluster.poly = poly;
        bestCluster.distanceKm = leg.distanceKm;
      }
    } else {
      clusters.push({
        rep: leg,
        checkpoints,
        poly,
        distanceKm: leg.distanceKm,
        legs: [leg]
      });
    }
  }

  clusters.sort((a, b) => {
    const minA = Math.min(...a.legs.map(l => l.train?.durationSec || Infinity));
    const minB = Math.min(...b.legs.map(l => l.train?.durationSec || Infinity));
    return minA - minB || b.legs.length - a.legs.length || a.distanceKm - b.distanceKm;
  });

  return clusters.map((c, idx) => {
    const durations = c.legs.map(l => l.train?.durationSec).filter(Number.isFinite);
    const fastCount = c.legs.filter(l => l.train?.fast).length;
    const convCount = c.legs.length - fastCount;
    return {
      id: `corridor-${idx + 1}`,
      index: idx,
      color: PAIR_CORRIDOR_COLORS[idx % PAIR_CORRIDOR_COLORS.length],
      label: pickCorridorViaLabel(c, clusters),
      distanceKm: Math.round(c.distanceKm),
      mapCoords: c.rep.mapCoords,
      coords: c.rep.coords,
      tripIds: new Set(c.legs.map(l => l.tripId)),
      sampledCount: c.legs.length,
      fastCount,
      convCount,
      minDurationSec: durations.length ? Math.min(...durations) : null,
      maxDurationSec: durations.length ? Math.max(...durations) : null,
      osmRouted: Boolean(c.rep.osmRouted)
    };
  });
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    PAIR_CORRIDOR_COLORS,
    normalizeStationToken,
    parseStationPairQuery,
    parsePairClockSeconds,
    formatPairHHMM,
    formatPairDuration,
    shiftIsoDate,
    buildPairCalendarMatcher,
    intersectDirectStationTrains,
    selectRepresentativePairTrips,
    tripNeedsDisplayLegs,
    sliceTripLegGeometry,
    samplePolylineCheckpoints,
    maxCheckpointSeparationKm,
    clusterCorridors
  };
}
