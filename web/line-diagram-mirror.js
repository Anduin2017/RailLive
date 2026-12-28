'use strict';

// Split-Screen Time-Space Mirror (#4): docks the single-line Running Diagram to the
// bottom half of the viewport while keeping the top 2m railway map live and synchronized
// to cursor (time, km) hover, track crosshair projection, and crossing/overtake detection.
// Pure math helpers are exported via module.exports for Node unit testing.

function clampVal(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

function projectPointToSegment(px, py, ax, ay, bx, by) {
  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  const t = lenSq > 1e-12 ? clampVal(((px - ax) * dx + (py - ay) * dy) / lenSq, 0, 1) : 0;
  const qx = ax + dx * t;
  const qy = ay + dy * t;
  const cosLat = Math.max(0.15, Math.cos(((py + qy) * 0.5) * Math.PI / 180));
  const distM = 111320 * Math.hypot((px - qx) * cosLat, py - qy);
  return {coord: [qx, qy], distM};
}

// Snap a map-coordinate point to the nearest point on a line's track polylines within maxDistM.
function snapToLineTracks(mapCoord, tracks, maxDistM = 15000) {
  if (!Array.isArray(mapCoord) || !Array.isArray(tracks) || !tracks.length) return mapCoord;
  const [px, py] = mapCoord;
  let bestCoord = mapCoord;
  let bestDist = maxDistM;
  for (const poly of tracks) {
    if (!Array.isArray(poly) || poly.length < 2) continue;
    for (let i = 1; i < poly.length; i++) {
      const a = poly[i - 1], b = poly[i];
      if (!a || !b) continue;
      const hit = projectPointToSegment(px, py, a[0], a[1], b[0], b[1]);
      if (hit.distM < bestDist) {
        bestDist = hit.distM;
        bestCoord = hit.coord;
      }
    }
  }
  return bestCoord;
}

// Interpolate a railway line's WGS84 / map position at a given cumulative mileage km.
function interpolateLineGeoAtKm(stations, km, tracks = null, toMapFn = null) {
  if (!Array.isArray(stations) || !stations.length || !Number.isFinite(km)) return null;
  const valid = stations.filter(s => Number.isFinite(s?.km) && Number.isFinite(s?.lon) && Number.isFinite(s?.lat));
  if (!valid.length) return null;

  let nearest = valid[0];
  let nearestDelta = Math.abs(valid[0].km - km);
  for (let i = 1; i < valid.length; i++) {
    const d = Math.abs(valid[i].km - km);
    if (d < nearestDelta) {
      nearest = valid[i];
      nearestDelta = d;
    }
  }

  let lon, lat;
  if (km <= valid[0].km) {
    lon = valid[0].lon;
    lat = valid[0].lat;
  } else if (km >= valid[valid.length - 1].km) {
    lon = valid[valid.length - 1].lon;
    lat = valid[valid.length - 1].lat;
  } else {
    let lo = 0;
    for (let i = 0; i < valid.length - 1; i++) {
      if (valid[i].km <= km && km <= valid[i + 1].km) {
        lo = i;
        break;
      }
    }
    const a = valid[lo], b = valid[lo + 1];
    const span = b.km - a.km;
    const f = span > 1e-6 ? clampVal((km - a.km) / span, 0, 1) : 0;
    lon = a.lon + (b.lon - a.lon) * f;
    lat = a.lat + (b.lat - a.lat) * f;
  }

  const convert = typeof toMapFn === 'function'
    ? toMapFn
    : (typeof toMapCoordinates === 'function' ? toMapCoordinates : p => p);
  const rawMapCoord = convert([lon, lat]);
  const mapCoord = Array.isArray(tracks) && tracks.length
    ? snapToLineTracks(rawMapCoord, tracks, 15000)
    : rawMapCoord;

  return {
    lon,
    lat,
    mapCoord,
    km,
    nearestStation: {id: nearest.id, name: nearest.name, km: nearest.km, deltaKm: nearestDelta}
  };
}

// Inverse of yOfKm: map canvas Y pixel back to line mileage km in [0, totalKm].
function kmFromDiagramY(py, layout, totalKm) {
  if (!layout || !(totalKm > 0)) return 0;
  const usableH = Math.max(1, layout.height - layout.top - layout.bottom - layout.padY * 2);
  const frac = (py - (layout.top + layout.padY)) / usableH;
  return clampVal(frac, 0, 1) * totalKm;
}

// Exact 2D segment intersection for two time-distance segments [(t0,k0)->(t1,k1)] and [(u0,j0)->(u1,j1)].
function intersectTimeKmSegments(a, b) {
  const x1 = a.t0, y1 = a.km0, x2 = a.t1, y2 = a.km1;
  const x3 = b.t0, y3 = b.km0, x4 = b.t1, y4 = b.km1;
  const denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4);
  if (Math.abs(denom) < 1e-6) return null;
  const t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom;
  const u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denom;
  if (t < 0 || t > 1 || u < 0 || u > 1) return null;
  return {
    timeSec: x1 + t * (x2 - x1),
    km: y1 + t * (y2 - y1)
  };
}

// Detect the closest train crossing (meet or overtake) near cursor (px, py) on the diagram.
function findDiagramCrossing(trains, px, py, xOfTime, yOfKm, radiusPx = 14) {
  if (!Array.isArray(trains) || trains.length < 2) return null;
  const candidates = [];
  const pad = radiusPx + 12;
  for (const tr of trains) {
    for (const seg of tr.segments || []) {
      const x0 = xOfTime(seg.t0), x1 = xOfTime(seg.t1);
      const y0 = yOfKm(seg.km0), y1 = yOfKm(seg.km1);
      if (px < Math.min(x0, x1) - pad || px > Math.max(x0, x1) + pad) continue;
      if (py < Math.min(y0, y1) - pad || py > Math.max(y0, y1) + pad) continue;
      // Ignore pure horizontal station-dwell segments when looking for running crosses unless paired with a running leg.
      candidates.push({tr, seg, isDwell: Math.abs(seg.km1 - seg.km0) < 0.05});
    }
  }
  let best = null;
  let bestDist = radiusPx;
  for (let i = 0; i < candidates.length; i++) {
    for (let j = i + 1; j < candidates.length; j++) {
      const ca = candidates[i], cb = candidates[j];
      if (ca.tr.key === cb.tr.key) continue;
      if (ca.isDwell && cb.isDwell) continue;
      const hit = intersectTimeKmSegments(ca.seg, cb.seg);
      if (!hit) continue;
      const hx = xOfTime(hit.timeSec);
      const hy = yOfKm(hit.km);
      const d = Math.hypot(hx - px, hy - py);
      if (d < bestDist) {
        bestDist = d;
        best = {
          trainA: ca.tr,
          trainB: cb.tr,
          timeSec: hit.timeSec,
          km: hit.km,
          x: hx,
          y: hy,
          kind: ca.tr.dir === cb.tr.dir ? 'overtake' : 'meet'
        };
      }
    }
  }
  return best;
}

if (typeof document !== 'undefined') {
  window.lineDiagramMirror = (() => {
    let split = false;
    let syncClock = true;
    let hover = null; // {px, py, timeSec, km, geo, crossing}
    let marker = null;
    let markerLabel = null;
    let syncTimer = null;
    let lastSyncAt = 0;
    let pendingTimeMs = null;

    function ensureMarker() {
      if (marker || typeof map === 'undefined' || !map || typeof mapboxgl === 'undefined') return marker;
      const root = document.createElement('div');
      root.className = 'diagram-mirror-marker';
      const pulse = document.createElement('span');
      pulse.className = 'diagram-mirror-pulse';
      const core = document.createElement('span');
      core.className = 'diagram-mirror-core';
      markerLabel = document.createElement('span');
      markerLabel.className = 'diagram-mirror-tag';
      root.append(pulse, core, markerLabel);
      marker = new mapboxgl.Marker({element: root, anchor: 'center'});
      return marker;
    }

    function clearMarker() {
      hover = null;
      if (syncTimer) {
        clearTimeout(syncTimer);
        syncTimer = null;
      }
      pendingTimeMs = null;
      if (marker) {
        marker.remove();
      }
    }

    function applyClockPreview(targetMs) {
      lastSyncAt = performance.now();
      if (typeof liveTimeline !== 'undefined') {
        liveTimeline.jump(targetMs);
      }
    }

    function scheduleClockPreview(targetMs) {
      if (!split || !syncClock) return;
      const elapsed = performance.now() - lastSyncAt;
      if (elapsed >= 50 && !syncTimer) {
        applyClockPreview(targetMs);
        return;
      }
      pendingTimeMs = targetMs;
      if (syncTimer) return;
      syncTimer = setTimeout(() => {
        syncTimer = null;
        if (pendingTimeMs === null || !split || !syncClock) return;
        const t = pendingTimeMs;
        pendingTimeMs = null;
        applyClockPreview(t);
      }, Math.max(16, 50 - elapsed));
    }

    function updateHover({px, py, timeSec, km, dateStr, stations, tracks, trains, xOfTime, yOfKm}) {
      if (!split || !stations?.length) return null;
      const crossing = findDiagramCrossing(trains, px, py, xOfTime, yOfKm, 14);
      const useTime = crossing ? crossing.timeSec : timeSec;
      const useKm = crossing ? crossing.km : km;
      const geo = interpolateLineGeoAtKm(stations, useKm, tracks);
      if (!geo) return null;

      hover = {
        px: crossing ? crossing.x : px,
        py: crossing ? crossing.y : py,
        timeSec: useTime,
        km: useKm,
        geo,
        crossing
      };

      const m = ensureMarker();
      if (m && typeof map !== 'undefined' && map) {
        m.setLngLat(geo.mapCoord).addTo(map);
        const clockTxt = typeof formatDiagramClock === 'function' ? formatDiagramClock(useTime) : '';
        const nearTxt = geo.nearestStation
          ? (geo.nearestStation.deltaKm <= 3 ? geo.nearestStation.name : `${geo.nearestStation.name}附近`)
          : `${Math.round(useKm)} km`;
        if (markerLabel) {
          if (crossing) {
            const tag = crossing.kind === 'overtake' ? '越行' : '会车';
            markerLabel.textContent = `${tag} ${crossing.trainA.number} × ${crossing.trainB.number} · ${clockTxt}`;
            markerLabel.dataset.crossing = crossing.kind;
          } else {
            markerLabel.textContent = `${clockTxt} · ${nearTxt} (${Math.round(useKm)} km)`;
            delete markerLabel.dataset.crossing;
          }
        }
      }

      if (syncClock && dateStr && typeof liveTimeline !== 'undefined') {
        const clampedSec = Math.max(0, Math.min(86399, Math.round(useTime)));
        scheduleClockPreview(liveTimeline.midnight(dateStr) + clampedSec * 1000);
      }
      return hover;
    }

    function focusHoverOnMap(targetHover = hover) {
      if (!targetHover?.geo || typeof map === 'undefined' || !map) return;
      const bottomPad = split ? Math.round(window.innerHeight * 0.46) + 24 : 24;
      map.once('moveend', () => {
        if (typeof liveTimeline !== 'undefined') liveTimeline.refreshPausedMap();
      });
      map.easeTo({
        center: targetHover.geo.mapCoord,
        zoom: Math.max(map.getZoom(), 12.2),
        padding: {top: 32, left: 24, right: 24, bottom: bottomPad},
        duration: 420
      });
    }

    function drawCrosshair(ctx, layout, dark) {
      if (!split || !hover || !layout) return;
      const {px, py, crossing} = hover;
      if (px < layout.left || py < layout.top) return;
      ctx.save();
      ctx.strokeStyle = crossing
        ? (dark ? 'rgba(251, 191, 36, 0.85)' : 'rgba(217, 119, 6, 0.85)')
        : (dark ? 'rgba(94, 224, 186, 0.65)' : 'rgba(35, 101, 83, 0.55)');
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(px + 0.5, layout.top);
      ctx.lineTo(px + 0.5, layout.height - layout.bottom);
      ctx.moveTo(layout.left, py + 0.5);
      ctx.lineTo(layout.width - layout.right, py + 0.5);
      ctx.stroke();
      ctx.setLineDash([]);

      if (crossing) {
        ctx.fillStyle = dark ? '#fbbf24' : '#d97706';
        ctx.strokeStyle = dark ? '#0f1720' : '#ffffff';
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(px, py - 7);
        ctx.lineTo(px + 7, py);
        ctx.lineTo(px, py + 7);
        ctx.lineTo(px - 7, py);
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
      } else {
        ctx.fillStyle = dark ? '#5ee0ba' : '#236553';
        ctx.strokeStyle = dark ? '#0f1720' : '#ffffff';
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(px, py, 4.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
      ctx.restore();
    }

    function setSplit(nextSplit, dialogEl, activeLine, activeStations) {
      const enabled = Boolean(nextSplit);
      if (enabled === split) return split;
      split = enabled;
      document.body.classList.toggle('diagram-split-open', split);
      if (dialogEl) {
        dialogEl.classList.toggle('is-split', split);
      }
      if (!split) {
        clearMarker();
        if (typeof map !== 'undefined' && map) {
          map.easeTo({padding: {top: 0, bottom: 0, left: 0, right: 0}, duration: 240});
        }
      } else if (typeof map !== 'undefined' && map && activeStations?.length) {
        // Fit the railway corridor cleanly into the top half of the screen.
        const coords = activeStations
          .filter(s => Number.isFinite(s.lon) && Number.isFinite(s.lat))
          .map(s => (typeof toMapCoordinates === 'function' ? toMapCoordinates([s.lon, s.lat]) : [s.lon, s.lat]));
        if (coords.length >= 2 && typeof mapboxgl !== 'undefined') {
          const bounds = coords.reduce((box, pt) => box.extend(pt), new mapboxgl.LngLatBounds());
          map.fitBounds(bounds, {
            padding: {top: 56, left: 48, right: 48, bottom: Math.round(window.innerHeight * 0.46) + 32},
            maxZoom: 11,
            duration: 450
          });
        }
        if (typeof setPanelWindow === 'function') setPanelWindow('closed');
      }
      return split;
    }

    function setSyncClock(nextSync) {
      syncClock = Boolean(nextSync);
      return syncClock;
    }

    function teardown(dialogEl) {
      split = false;
      document.body.classList.remove('diagram-split-open');
      if (dialogEl) dialogEl.classList.remove('is-split');
      clearMarker();
      if (typeof map !== 'undefined' && map) {
        try {
          map.easeTo({padding: {top: 0, bottom: 0, left: 0, right: 0}, duration: 200});
        } catch {}
      }
    }

    document.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || !split) return;
      const dlg = document.querySelector('#line-diagram-dialog');
      if (dlg?.open) {
        event.preventDefault();
        dlg.close();
      }
    });

    return {
      get isSplit() { return split; },
      get syncClock() { return syncClock; },
      get hoverState() { return hover; },
      setSplit,
      setSyncClock,
      updateHover,
      clearMarker,
      focusHoverOnMap,
      drawCrosshair,
      teardown
    };
  })();
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    snapToLineTracks,
    interpolateLineGeoAtKm,
    kmFromDiagramY,
    intersectTimeKmSegments,
    findDiagramCrossing
  };
}
