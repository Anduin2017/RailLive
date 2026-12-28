'use strict';

// Real OSM Station Yard Track Extractor & Conflict-Free Parked Consist Allocator (Pure Frontend).
// At high zoom (z >= 14.5), reads already-loaded 2m OSM vector tiles (`osm-rail`: rail + platform)
// to spread simultaneously parked consists onto distinct, real platform-adjacent tracks, evacuate
// platform-less through mainlines, center consists cleanly inside platforms, keep sticky slot
// stability across time/selection, and smoothly ease lateral throat transitions on arrival/departure.
// Pure algorithms are exported via module.exports for Node unit testing.

const YARD_CLUSTER_RADIUS_M = 460;
const YARD_SEARCH_RADIUS_M = 580;
const YARD_AXIS_TOL_DEG = 24;
const YARD_SAME_TRACK_LATERAL_M = 2.6;
const YARD_CONFLICT_LATERAL_M = 3.8;
const YARD_COMFORT_LATERAL_M = 12.5;
const YARD_MOVING_ADJACENT_M = 14;
const YARD_MAX_SHIFT_LATERAL_M = 185;
const YARD_PLATFORM_EDGE_MAX_M = 7.5;
const YARD_PLATFORM_MIN_OVERLAP_M = 75;
const YARD_MIN_TRACK_LEN_M = 140;
const YARD_CONSIST_LEN_M = 210;
const YARD_THROAT_EASE_M = 190;
const YARD_STICKY_MAX = 600;

function angleDiffMod180(a, b) {
  const d = Math.abs((((a - b) % 180) + 180) % 180);
  return d > 90 ? 180 - d : d;
}

function normalizeAxis180(deg) {
  return ((deg % 180) + 180) % 180;
}

function makeYardFrame(refLon, refLat, axisDeg) {
  const cosLat = Math.max(0.15, Math.cos(refLat * Math.PI / 180));
  const rad = normalizeAxis180(axisDeg) * Math.PI / 180;
  const ux = Math.sin(rad);
  const uy = Math.cos(rad);
  const nx = uy;
  const ny = -ux;
  return {
    refLon,
    refLat,
    cosLat,
    axisDeg: normalizeAxis180(axisDeg),
    ux,
    uy,
    nx,
    ny,
    toXY([lon, lat]) {
      return [(lon - refLon) * 111320 * cosLat, (lat - refLat) * 111320];
    },
    fromXY([x, y]) {
      return [refLon + x / (111320 * cosLat), refLat + y / 111320];
    },
    toUV([x, y]) {
      return [x * ux + y * uy, x * nx + y * ny];
    },
    uvToXY(u, v) {
      return [u * ux + v * nx, u * uy + v * ny];
    }
  };
}

function segmentBearingDeg(a, b) {
  return ((Math.atan2(b[0] - a[0], b[1] - a[1]) * 180 / Math.PI) + 360) % 360;
}

function extractPlatformZones(platformFeatures, frame) {
  const zones = [];
  for (const feat of platformFeatures || []) {
    const g = feat?.geometry;
    if (!g) continue;
    const rings = g.type === 'Polygon'
      ? [g.coordinates[0]]
      : g.type === 'MultiPolygon'
        ? g.coordinates.map(poly => poly[0])
        : [];
    for (const ring of rings) {
      if (!Array.isArray(ring) || ring.length < 4) continue;
      let uMin = Infinity, uMax = -Infinity, vMin = Infinity, vMax = -Infinity;
      for (const pt of ring) {
        const xy = frame.toXY(pt);
        const [u, v] = frame.toUV(xy);
        if (u < uMin) uMin = u;
        if (u > uMax) uMax = u;
        if (v < vMin) vMin = v;
        if (v > vMax) vMax = v;
      }
      if (uMax < -YARD_SEARCH_RADIUS_M || uMin > YARD_SEARCH_RADIUS_M) continue;
      if (vMax < -260 || vMin > 260) continue;
      const len = uMax - uMin;
      const width = vMax - vMin;
      // Ignore tiny shelters or huge station concourse roofs spanning across all tracks.
      if (len < 55 || width > 34) continue;
      zones.push({uMin, uMax, vMin, vMax, vMid: (vMin + vMax) * 0.5, length: len});
    }
  }
  return zones;
}

function collectAlignedTrackSegments(railFeatures, frame) {
  const pieces = [];
  for (const feat of railFeatures || []) {
    const g = feat?.geometry;
    const props = feat?.properties || {};
    if (!g) continue;
    const service = props.service || '';
    if (service === 'crossover' || service === 'spur') continue;
    const railType = props.type || '';
    if (!['HSR', 'RR', 'R', 'R2', 'YARD', 'MINOR'].includes(railType)) continue;
    const isSiding = service === 'siding' || service === 'yard' || railType === 'YARD' || railType === 'MINOR';
    const isMainTrunk = props.trunk === '1' && !isSiding;
    const brunnel = props.brunnel || '';

    const lines = g.type === 'LineString'
      ? [g.coordinates]
      : g.type === 'MultiLineString'
        ? g.coordinates
        : [];

    for (const coords of lines) {
      if (!Array.isArray(coords) || coords.length < 2) continue;
      let current = [];
      const flush = () => {
        if (current.length < 2) {
          current = [];
          return;
        }
        // Orient consistently along increasing u.
        if (current[0].u > current[current.length - 1].u) current.reverse();
        const uMin = current[0].u;
        const uMax = current[current.length - 1].u;
        if (uMax - uMin >= 35) {
          const vs = current.map(p => p.v).sort((a, b) => a - b);
          const medianV = vs[vs.length >> 1];
          pieces.push({
            pts: current,
            uMin,
            uMax,
            medianV,
            length: uMax - uMin,
            isSiding,
            isMainTrunk,
            railType,
            brunnel
          });
        }
        current = [];
      };

      for (let i = 1; i < coords.length; i++) {
        const aXY = frame.toXY(coords[i - 1]);
        const bXY = frame.toXY(coords[i]);
        const mx = (aXY[0] + bXY[0]) * 0.5;
        const my = (aXY[1] + bXY[1]) * 0.5;
        const segLen = Math.hypot(bXY[0] - aXY[0], bXY[1] - aXY[1]);
        if (segLen < 0.2 || Math.hypot(mx, my) > YARD_SEARCH_RADIUS_M) {
          flush();
          continue;
        }
        const brg = segmentBearingDeg(aXY, bXY);
        if (angleDiffMod180(brg, frame.axisDeg) > YARD_AXIS_TOL_DEG) {
          flush();
          continue;
        }
        const aUV = frame.toUV(aXY);
        const bUV = frame.toUV(bXY);
        if (!current.length) current.push({x: aXY[0], y: aXY[1], u: aUV[0], v: aUV[1]});
        current.push({x: bXY[0], y: bXY[1], u: bUV[0], v: bUV[1]});
      }
      flush();
    }
  }
  return pieces;
}

function evalVAtU(pts, targetU) {
  if (!pts.length) return 0;
  if (targetU <= pts[0].u) return pts[0].v;
  if (targetU >= pts[pts.length - 1].u) return pts[pts.length - 1].v;
  let lo = 0, hi = pts.length - 1;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >>> 1;
    if (pts[mid].u <= targetU) lo = mid;
    else hi = mid;
  }
  const du = pts[hi].u - pts[lo].u;
  const f = du > 1e-6 ? (targetU - pts[lo].u) / du : 0;
  return pts[lo].v + (pts[hi].v - pts[lo].v) * f;
}

function stitchCollinearTrackPieces(pieces) {
  if (!pieces.length) return [];
  const sorted = [...pieces].sort((a, b) => a.medianV - b.medianV || a.uMin - b.uMin);
  const groups = [];

  for (const piece of sorted) {
    let bestGroup = null;
    let bestV = Infinity;
    for (const grp of groups) {
      if (Math.abs(piece.medianV - grp.medianV) > YARD_SAME_TRACK_LATERAL_M + 1.4) continue;
      // Check longitudinal proximity or overlap + exact lateral coincidence.
      const ov0 = Math.max(piece.uMin, grp.uMin);
      const ov1 = Math.min(piece.uMax, grp.uMax);
      let vDiff;
      if (ov1 >= ov0) {
        const midU = (ov0 + ov1) * 0.5;
        vDiff = Math.abs(evalVAtU(piece.pts, midU) - evalVAtU(grp.pts, midU));
      } else {
        const gap = Math.max(piece.uMin - grp.uMax, grp.uMin - piece.uMax);
        if (gap > 55) continue;
        const pEnd = piece.uMin > grp.uMax ? piece.pts[0] : piece.pts[piece.pts.length - 1];
        const gEnd = piece.uMin > grp.uMax ? grp.pts[grp.pts.length - 1] : grp.pts[0];
        vDiff = Math.abs(pEnd.v - gEnd.v);
      }
      if (vDiff <= YARD_SAME_TRACK_LATERAL_M && vDiff < bestV) {
        bestV = vDiff;
        bestGroup = grp;
      }
    }

    if (bestGroup) {
      bestGroup.items.push(piece);
      const merged = [...bestGroup.pts, ...piece.pts].sort((a, b) => a.u - b.u);
      const dedup = [merged[0]];
      for (let i = 1; i < merged.length; i++) {
        if (merged[i].u - dedup[dedup.length - 1].u >= 0.8) dedup.push(merged[i]);
      }
      bestGroup.pts = dedup;
      bestGroup.uMin = dedup[0].u;
      bestGroup.uMax = dedup[dedup.length - 1].u;
      const vs = dedup.map(p => p.v).sort((a, b) => a - b);
      bestGroup.medianV = vs[vs.length >> 1];
    } else {
      groups.push({
        items: [piece],
        pts: [...piece.pts],
        uMin: piece.uMin,
        uMax: piece.uMax,
        medianV: piece.medianV
      });
    }
  }

  return groups;
}

// Extract deduplicated, platform-scored physical station yard tracks from OSM rail & platform features.
function extractYardTracks(railFeatures, platformFeatures, refLon, refLat, axisDeg) {
  const frame = makeYardFrame(refLon, refLat, axisDeg);
  const platZones = extractPlatformZones(platformFeatures, frame);
  const pieces = collectAlignedTrackSegments(railFeatures, frame);
  const groups = stitchCollinearTrackPieces(pieces);

  const tracks = [];
  for (const grp of groups) {
    const lengthM = grp.uMax - grp.uMin;
    if (lengthM < YARD_MIN_TRACK_LEN_M) continue;

    let sidingLen = 0;
    let trunkLen = 0;
    let tunnelLen = 0;
    let totalLen = 0;
    for (const item of grp.items) {
      totalLen += item.length;
      if (item.isSiding) sidingLen += item.length;
      if (item.isMainTrunk) trunkLen += item.length;
      if (item.brunnel === 'tunnel') tunnelLen += item.length;
    }
    const isSiding = sidingLen >= totalLen * 0.45;
    const isMainTrunk = !isSiding && trunkLen >= totalLen * 0.5;
    const isTunnel = tunnelLen >= totalLen * 0.5;

    // Evaluate adjacency against all mapped OSM station platform polygons.
    let hasPlatform = false;
    let platU0 = Infinity;
    let platU1 = -Infinity;
    let minPlatEdgeM = Infinity;
    for (const pz of platZones) {
      const ov0 = Math.max(grp.uMin, pz.uMin);
      const ov1 = Math.min(grp.uMax, pz.uMax);
      if (ov1 - ov0 < YARD_PLATFORM_MIN_OVERLAP_M) continue;
      const midU = (ov0 + ov1) * 0.5;
      const tv = evalVAtU(grp.pts, midU);
      const edgeDist = tv < pz.vMin ? pz.vMin - tv : tv > pz.vMax ? tv - pz.vMax : 0;
      if (edgeDist < minPlatEdgeM) minPlatEdgeM = edgeDist;
      if (edgeDist <= YARD_PLATFORM_EDGE_MAX_M) {
        hasPlatform = true;
        if (ov0 < platU0) platU0 = ov0;
        if (ov1 > platU1) platU1 = ov1;
      }
    }

    if (!hasPlatform) {
      platU0 = grp.uMin;
      platU1 = grp.uMax;
    }

    // Priority tiers:
    //   0 = real platform-adjacent siding (ideal stopping track; leaves through mainlines clear)
    //   1 = real platform-adjacent mainline/bay track (e.g., terminal bays & Nanjing South)
    //   2 = parallel station siding when station has no mapped OSM platform polygons
    //   3 = platform-less through mainline (last resort only)
    let tier = 3;
    if (hasPlatform && isSiding) tier = 0;
    else if (hasPlatform) tier = 1;
    else if (isSiding && lengthM >= 170) tier = 2;

    // Build deterministic spatial ID stable across frames & tile reloads.
    const vBin = Math.round(grp.medianV / 2.5);
    const uBin = Math.round(((platU0 + platU1) * 0.5) / 60);
    tracks.push({
      id: `v${vBin}_u${uBin}`,
      frame,
      pts: grp.pts,
      uMin: grp.uMin,
      uMax: grp.uMax,
      platU0,
      platU1,
      lengthM,
      medianV: grp.medianV,
      hasPlatform,
      isSiding,
      isMainTrunk,
      isTunnel,
      minPlatEdgeM,
      tier
    });
  }

  tracks.sort((a, b) => a.tier - b.tier || a.medianV - b.medianV);
  return {frame, platZones, tracks};
}

function sampleTrackAtU(track, targetU) {
  const pts = track.pts;
  const n = pts.length;
  if (!n) return [0, 0];
  if (targetU <= pts[0].u) {
    const p0 = pts[0];
    const p1 = pts[Math.min(1, n - 1)];
    const du = p1.u - p0.u;
    if (du > 1e-3) {
      const f = (targetU - p0.u) / du;
      return [p0.x + (p1.x - p0.x) * f, p0.y + (p1.y - p0.y) * f];
    }
    return [p0.x, p0.y];
  }
  if (targetU >= pts[n - 1].u) {
    const p0 = pts[Math.max(0, n - 2)];
    const p1 = pts[n - 1];
    const du = p1.u - p0.u;
    if (du > 1e-3) {
      const f = (targetU - p1.u) / du;
      return [p1.x + (p1.x - p0.x) * f, p1.y + (p1.y - p0.y) * f];
    }
    return [p1.x, p1.y];
  }
  let lo = 0, hi = n - 1;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >>> 1;
    if (pts[mid].u <= targetU) lo = mid;
    else hi = mid;
  }
  const du = pts[hi].u - pts[lo].u;
  const f = du > 1e-6 ? (targetU - pts[lo].u) / du : 0;
  return [
    pts[lo].x + (pts[hi].x - pts[lo].x) * f,
    pts[lo].y + (pts[hi].y - pts[lo].y) * f
  ];
}

// Build a centered, curved parked consist pose along a real OSM platform track so the full
// 210 m consist stays neatly inside the platform zone in the train's actual travel direction.
function buildTrackParkedPose(track, trainBearing, origCoord) {
  const frame = track.frame;
  const dirRad = (trainBearing - frame.axisDeg) * Math.PI / 180;
  const dirSign = Math.cos(dirRad) >= 0 ? 1 : -1;

  const p0 = track.platU0;
  const p1 = track.platU1;
  const pSpan = p1 - p0;
  const pCenter = (p0 + p1) * 0.5;
  const halfConsist = YARD_CONSIST_LEN_M * 0.5;

  let headU;
  if (track.hasPlatform && pSpan >= 100) {
    // Center the 210 m consist squarely inside the platform polygon.
    headU = pCenter + dirSign * halfConsist;
    const margin = 12;
    if (dirSign > 0) {
      headU = Math.min(p1 - margin, Math.max(p0 + YARD_CONSIST_LEN_M - margin, headU));
    } else {
      headU = Math.max(p0 + margin, Math.min(p1 - YARD_CONSIST_LEN_M + margin, headU));
    }
  } else {
    // Even without mapped OSM platform polygons, center the 210 m consist around the station
    // anchor so opposite-direction trains sit aligned side-by-side instead of hanging into throats.
    const origUV = frame.toUV(frame.toXY(origCoord));
    headU = origUV[0] + dirSign * halfConsist;
    const margin = 15;
    if (dirSign > 0) {
      headU = Math.min(track.uMax - margin, Math.max(track.uMin + YARD_CONSIST_LEN_M, headU));
    } else {
      headU = Math.max(track.uMin + margin, Math.min(track.uMax - YARD_CONSIST_LEN_M, headU));
    }
  }

  const coordFn = s => {
    const u = headU + dirSign * s;
    return frame.fromXY(sampleTrackAtU(track, u));
  };
  const headXY = sampleTrackAtU(track, headU);
  const backXY = sampleTrackAtU(track, headU - dirSign * 24);
  const headCoord = frame.fromXY(headXY);
  const bearing = Math.hypot(headXY[0] - backXY[0], headXY[1] - backXY[1]) > 0.5
    ? segmentBearingDeg(backXY, headXY)
    : trainBearing;

  const origXY = frame.toXY(origCoord);
  const shiftLon = headCoord[0] - origCoord[0];
  const shiftLat = headCoord[1] - origCoord[1];
  const shiftM = Math.hypot(headXY[0] - origXY[0], headXY[1] - origXY[1]);

  return {
    trackId: track.id,
    tier: track.tier,
    at: 0,
    coord: coordFn,
    headCoord,
    bearing,
    shiftLon,
    shiftLat,
    shiftM
  };
}

// Smooth cubic ease of lateral turnout shift near a station throat when a train arrives onto
// or departs from a reassigned platform track (eliminating sideways snapping at t=arrive/depart).
function applyThroatEaseCurve(baseCoord, at, stopAt, shiftLon, shiftLat, easeM = YARD_THROAT_EASE_M) {
  if (!Number.isFinite(shiftLon) || !Number.isFinite(shiftLat)) return baseCoord;
  if (Math.abs(shiftLon) < 1e-7 && Math.abs(shiftLat) < 1e-7) return baseCoord;
  const distFromStop = Math.abs(at - stopAt);
  if (distFromStop >= easeM + YARD_CONSIST_LEN_M) return baseCoord;
  return s => {
    const q = baseCoord(s);
    const d = Math.abs(s - stopAt);
    if (d >= easeM) return q;
    const u = Math.max(0, Math.min(1, d / easeM));
    const f = 1 - u * u * (3 - 2 * u);
    return [q[0] + f * shiftLon, q[1] + f * shiftLat];
  };
}

// Conflict-free, sticky, arrival-ordered slot allocation for a yard cluster of parked candidates.
// candidates: [{visitKey, dwellStartSec, dwellRank, dwellRemaining, origCoord, origBearing, isSelected}]
// movingCoords: [[lon, lat], ...] of currently moving trains near this cluster.
// stickyMap: Map<visitKey, trackId> persisted across frames so trains never hop tracks.
function allocateYardSlots(candidates, yardData, movingCoords = [], stickyMap = new Map()) {
  const results = new Map();
  if (!candidates?.length || !yardData?.tracks?.length) return results;

  const {frame, tracks} = yardData;
  const hasPlatformOrSiding = tracks.some(t => t.tier <= 2);
  const trackById = new Map(tracks.map(t => [t.id, t]));

  // Mark tracks currently occupied by or immediately adjacent to a passing moving through-train.
  const movingBlockedIds = new Set();
  const movingAdjacentIds = new Set();
  for (const mCoord of movingCoords || []) {
    const mXY = frame.toXY(mCoord);
    const [mu, mv] = frame.toUV(mXY);
    for (const tr of tracks) {
      if (mu < tr.uMin - 120 || mu > tr.uMax + 120) continue;
      const dv = Math.abs(mv - evalVAtU(tr.pts, mu));
      if (dv <= YARD_CONFLICT_LATERAL_M + 0.7) {
        movingBlockedIds.add(tr.id);
      } else if (dv <= YARD_MOVING_ADJACENT_M) {
        movingAdjacentIds.add(tr.id);
      }
    }
  }

  const usedTracks = [];
  const usedIds = new Set();
  const trackLateralGapToUsed = (tr) => {
    if (usedIds.has(tr.id)) return 0;
    let minGap = Infinity;
    const midU = (tr.platU0 + tr.platU1) * 0.5;
    for (const u of usedTracks) {
      const ov0 = Math.max(tr.platU0, u.platU0);
      const ov1 = Math.min(tr.platU1, u.platU1);
      if (ov1 - ov0 < -YARD_CONSIST_LEN_M * 0.6) continue;
      const testU = ov1 >= ov0 ? (ov0 + ov1) * 0.5 : midU;
      const gap = Math.abs(evalVAtU(tr.pts, testU) - evalVAtU(u.pts, testU));
      if (gap < minGap) minGap = gap;
    }
    return minGap;
  };
  const trackConflictsUsed = (tr) => trackLateralGapToUsed(tr) < YARD_CONFLICT_LATERAL_M;

  // Sort: selected train first, then sticky previously-assigned trains by arrival time,
  // then remaining trains by arrival time (first-come-first-served) for zero track-hopping.
  const ordered = [...candidates].sort((a, b) =>
    Number(Boolean(b.isSelected)) - Number(Boolean(a.isSelected)) ||
    Number(stickyMap.has(b.visitKey)) - Number(stickyMap.has(a.visitKey)) ||
    (a.dwellStartSec - b.dwellStartSec) ||
    (a.dwellRank - b.dwellRank) ||
    a.visitKey.localeCompare(b.visitKey)
  );

  for (const cand of ordered) {
    const origUV = frame.toUV(frame.toXY(cand.origCoord));
    const origV = origUV[1];
    let chosen = null;

    // 1. Honor sticky assignment from earlier frames if track is still valid & free.
    const stickyId = stickyMap.get(cand.visitKey);
    if (stickyId && trackById.has(stickyId)) {
      const stTr = trackById.get(stickyId);
      if (!trackConflictsUsed(stTr) && Math.abs(stTr.medianV - origV) <= YARD_MAX_SHIFT_LATERAL_M) {
        chosen = stTr;
      }
    }

    // 2. Otherwise pick the best unoccupied real OSM platform track in the same yard.
    if (!chosen) {
      let bestScore = null;
      for (const tr of tracks) {
        if (trackConflictsUsed(tr)) continue;
        const lateralShift = Math.abs(tr.medianV - origV);
        if (lateralShift > YARD_MAX_SHIFT_LATERAL_M) continue;
        // When real platform or siding tracks exist, strongly avoid through mainlines (tier 3).
        const tierPenalty = hasPlatformOrSiding && tr.tier >= 3 ? 280 : tr.tier * 28;
        const movingPenalty = movingBlockedIds.has(tr.id) ? 160 : movingAdjacentIds.has(tr.id) ? 48 : 0;
        // Prefer spreading parked consists across separate island platforms (~14-20 m) before
        // doubling up on immediately adjacent 5 m siding pairs when spare tracks exist.
        const adjacentPenalty = trackLateralGapToUsed(tr) < YARD_COMFORT_LATERAL_M ? 38 : 0;
        const score = tierPenalty + movingPenalty + adjacentPenalty + lateralShift;
        if (bestScore === null || score < bestScore) {
          bestScore = score;
          chosen = tr;
        }
      }
    }

    if (!chosen) continue;
    usedIds.add(chosen.id);
    usedTracks.push(chosen);

    // Maintain bounded LRU sticky cache.
    if (stickyMap.has(cand.visitKey)) stickyMap.delete(cand.visitKey);
    stickyMap.set(cand.visitKey, chosen.id);
    if (stickyMap.size > YARD_STICKY_MAX) {
      const oldest = stickyMap.keys().next().value;
      if (oldest !== undefined) stickyMap.delete(oldest);
    }

    results.set(cand.visitKey, buildTrackParkedPose(chosen, cand.origBearing, cand.origCoord));
  }

  return results;
}

if (typeof document !== 'undefined') {
  window.stationYardSlots = (() => {
    const stickyTrackByVisit = new Map();
    const resolvedPoseByVisit = new Map();
    const recentShiftByVisit = new Map();
    const yardCache = new Map();
    const MAX_CACHE = 24;
    let tileVersion = 0;
    let sourceBound = false;
    let refreshTimer = null;

    function bindMapSourceListener() {
      if (sourceBound || typeof map === 'undefined' || !map) return;
      sourceBound = true;
      map.on('sourcedata', event => {
        if (event.sourceId !== 'osm-rail') return;
        if (!event.isSourceLoaded && !event.tile) return;
        tileVersion++;
        yardCache.clear();
        clearTimeout(refreshTimer);
        refreshTimer = setTimeout(() => {
          if (typeof regionLive !== 'undefined' && typeof liveTimeline !== 'undefined' && (map?.getZoom?.() ?? 0) >= parkedConsistMinZoom) {
            regionLive.tick(liveTimeline.time(), true);
            liveTimeline.trainCamera?.draw(true);
          }
        }, 60);
      });
    }

    function queryYardTracks(refLon, refLat, axisDeg) {
      if (typeof map === 'undefined' || !map || !map.getSource('osm-rail')) return null;
      bindMapSourceListener();
      const key = `${tileVersion}|${Math.round(refLon * 400)}|${Math.round(refLat * 400)}|${Math.round(normalizeAxis180(axisDeg) / 8)}`;
      if (yardCache.has(key)) return yardCache.get(key);

      let railFeatures = [];
      let platFeatures = [];
      try {
        railFeatures = map.querySourceFeatures('osm-rail', {sourceLayer: 'rail'}) || [];
        platFeatures = map.querySourceFeatures('osm-rail', {sourceLayer: 'platform'}) || [];
      } catch {
        return null;
      }
      if (!railFeatures.length) return null;

      const data = extractYardTracks(railFeatures, platFeatures, refLon, refLat, axisDeg);
      if (yardCache.size >= MAX_CACHE) {
        const oldest = yardCache.keys().next().value;
        if (oldest !== undefined) yardCache.delete(oldest);
      }
      yardCache.set(key, data);
      return data;
    }

    function recordRecentShift(visitKey, pose) {
      if (!visitKey || !pose) return;
      if (recentShiftByVisit.has(visitKey)) recentShiftByVisit.delete(visitKey);
      recentShiftByVisit.set(visitKey, {
        shiftLon: pose.shiftLon,
        shiftLat: pose.shiftLat,
        trackId: pose.trackId
      });
      if (recentShiftByVisit.size > YARD_STICKY_MAX) {
        const oldest = recentShiftByVisit.keys().next().value;
        if (oldest !== undefined) recentShiftByVisit.delete(oldest);
      }
    }

    // Group parked candidates into spatial/orientation yard clusters and assign every candidate
    // a conflict-free real OSM platform track pose.
    function resolveFrame(candidates, movingCoords = []) {
      const assigned = new Map();
      if (!candidates?.length) return assigned;

      const clusters = [];
      for (const cand of candidates) {
        let joined = null;
        for (const cl of clusters) {
          if (angleDiffMod180(cand.origBearing, cl.axisDeg) > YARD_AXIS_TOL_DEG) continue;
          const d = geoDistM(cand.origCoord, [cl.refLon, cl.refLat]);
          if (d <= YARD_CLUSTER_RADIUS_M) {
            joined = cl;
            break;
          }
        }
        if (joined) {
          joined.items.push(cand);
          const n = joined.items.length;
          joined.refLon += (cand.origCoord[0] - joined.refLon) / n;
          joined.refLat += (cand.origCoord[1] - joined.refLat) / n;
        } else {
          clusters.push({
            refLon: cand.origCoord[0],
            refLat: cand.origCoord[1],
            axisDeg: normalizeAxis180(cand.origBearing),
            items: [cand]
          });
        }
      }

      for (const cl of clusters) {
        const yardData = queryYardTracks(cl.refLon, cl.refLat, cl.axisDeg);
        if (!yardData?.tracks?.length) continue;
        const nearMoving = (movingCoords || []).filter(mc => geoDistM(mc, [cl.refLon, cl.refLat]) <= YARD_SEARCH_RADIUS_M);
        const slotMap = allocateYardSlots(cl.items, yardData, nearMoving, stickyTrackByVisit);
        for (const [vk, pose] of slotMap) {
          assigned.set(vk, pose);
          resolvedPoseByVisit.set(vk, pose);
          recordRecentShift(vk, pose);
        }
      }
      if (resolvedPoseByVisit.size > YARD_STICKY_MAX) {
        while (resolvedPoseByVisit.size > YARD_STICKY_MAX) {
          const oldest = resolvedPoseByVisit.keys().next().value;
          if (oldest === undefined) break;
          resolvedPoseByVisit.delete(oldest);
        }
      }
      return assigned;
    }

    // Single-train lookup for train-panel.js so clicking a parked train stays glued to the exact
    // same real OSM platform track without a millimeter jump.
    function resolveSelectedParked(visitKey, origCoord, origBearing, dwellStartSec = 0) {
      if (visitKey && resolvedPoseByVisit.has(visitKey)) {
        return resolvedPoseByVisit.get(visitKey);
      }
      const yardData = queryYardTracks(origCoord[0], origCoord[1], origBearing);
      if (!yardData?.tracks?.length) return null;
      const slotMap = allocateYardSlots(
        [{visitKey, dwellStartSec, dwellRank: 0, dwellRemaining: 0, origCoord, origBearing, isSelected: true}],
        yardData,
        [],
        stickyTrackByVisit
      );
      const pose = slotMap.get(visitKey) || null;
      if (pose) {
        resolvedPoseByVisit.set(visitKey, pose);
        recordRecentShift(visitKey, pose);
      }
      return pose;
    }

    function applyThroatEase(visitKey, baseCoord, at, stopAt) {
      if (!visitKey || !Number.isFinite(stopAt)) return baseCoord;
      const shift = recentShiftByVisit.get(visitKey);
      if (!shift) return baseCoord;
      return applyThroatEaseCurve(baseCoord, at, stopAt, shift.shiftLon, shift.shiftLat);
    }

    function reset() {
      stickyTrackByVisit.clear();
      resolvedPoseByVisit.clear();
      recentShiftByVisit.clear();
      yardCache.clear();
    }

    return {
      resolveFrame,
      resolveSelectedParked,
      applyThroatEase,
      reset,
      get stats() {
        return {
          stickyCount: stickyTrackByVisit.size,
          cachedYards: yardCache.size,
          tileVersion
        };
      }
    };
  })();
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    YARD_CONFLICT_LATERAL_M,
    YARD_PLATFORM_EDGE_MAX_M,
    angleDiffMod180,
    normalizeAxis180,
    makeYardFrame,
    extractYardTracks,
    buildTrackParkedPose,
    applyThroatEaseCurve,
    allocateYardSlots
  };
}
