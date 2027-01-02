'use strict';

// Pure-frontend Railfan Spotter engine (2 m OSM space-time tile scanning) + curated 2 m showcase landmarks.
const SPOTTER_RADII = [50, 150, 350, 800];
const SPOTTER_WINDOWS = [
  {id: 'all', label: '全天 24h', startSec: 0, endSec: 86400},
  {id: 'around', label: '当前 ±1h'},
  {id: 'morning', label: '上午', startSec: 6 * 3600, endSec: 12 * 3600},
  {id: 'afternoon', label: '下午', startSec: 12 * 3600, endSec: 18 * 3600},
  {id: 'evening', label: '晚间', startSec: 18 * 3600, endSec: 24 * 3600}
];
const SHOWCASE_LANDMARKS = [
  {id: 'zhengzhoudong', name: '郑州东', lon: 113.773253, lat: 34.760194, zoom: 15.4, stationId: 'ZAF'},
  {id: 'chunshen', name: '春申所', lon: 121.35877, lat: 31.08824, zoom: 15.6},
  {id: 'nanjingnan', name: '南京南', lon: 118.793052, lat: 31.970797, zoom: 15.4, stationId: 'NKH'},
  {id: 'beijingfengtai', name: '北京丰台', lon: 116.295342, lat: 39.849995, zoom: 15.4, stationId: 'FTP'},
  {id: 'westkowloon', name: '香港西九龙', lon: 114.164927, lat: 22.303681, zoom: 15.6, stationId: 'XJA'},
  {id: 'lhasa', name: '拉萨', lon: 91.068742, lat: 29.625862, zoom: 14.5, stationId: 'LSO'}
];

const COMPASS_LABELS = ['↑北', '↗东北', '→东', '↘东南', '↓南', '↙西南', '←西', '↖西北'];

function bearingToCompass(deg) {
  if (!Number.isFinite(deg)) return '';
  return COMPASS_LABELS[Math.round((((deg % 360) + 360) % 360) / 45) % 8];
}

function formatSpotClock(ms, dayMidnightMs) {
  const local = new Date(ms + 8 * 3600000);
  const hh = String(local.getUTCHours()).padStart(2, '0');
  const mm = String(local.getUTCMinutes()).padStart(2, '0');
  const ss = String(local.getUTCSeconds()).padStart(2, '0');
  const text = `${hh}:${mm}:${ss}`;
  if (!Number.isFinite(dayMidnightMs)) return text;
  const dayDelta = Math.floor((ms - dayMidnightMs) / 86400000);
  if (dayDelta > 0) return `${text} (+${dayDelta})`;
  if (dayDelta < 0) return `${text} (${dayDelta})`;
  return text;
}

function parseSpotParam(raw) {
  if (!raw || typeof raw !== 'string') return null;
  const tokens = raw.trim().split(',');
  if (tokens.length < 2) return null;
  const lon = Number(tokens[0]), lat = Number(tokens[1]);
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
  if (lon < 70 || lon > 140 || lat < 15 || lat > 56) return null;
  const rawR = tokens.length >= 3 && tokens[2] !== '' && Number.isFinite(Number(tokens[2]))
    ? Number(tokens[2]) : 350;
  const radiusM = Math.max(25, Math.min(2000, Math.round(rawR)));
  const rawWin = tokens.length >= 4 ? tokens[3].trim() : '';
  const windowId = SPOTTER_WINDOWS.some(w => w.id === rawWin) ? rawWin : 'all';
  return {lon, lat, radiusM, windowId};
}

function formatSpotParam(lon, lat, radiusM = 350, windowId = 'all') {
  const base = `${lon.toFixed(5)},${lat.toFixed(5)},${Math.round(radiusM)}`;
  return windowId && windowId !== 'all' ? `${base},${windowId}` : base;
}

function buildSpotShareSelection(spot, dateStr) {
  if (!spot || spot.fromGps) return null;
  return {
    spot: formatSpotParam(spot.lon, spot.lat, spot.radiusM, spot.windowId),
    date: dateStr
  };
}

// Find all distinct track passes of polyline pieces within radiusM of WGS-84 (lon, lat).
function projectPointToPieces(pieces, lon, lat, radiusM) {
  if (!pieces?.length || !(radiusM > 0)) return [];
  const rad = Math.PI / 180;
  const cosLat = Math.max(0.15, Math.cos(lat * rad));
  const degLatM = 111194.9266;
  const degLonM = degLatM * cosLat;
  const dLat = radiusM / degLatM;
  const dLon = radiusM / degLonM;
  const maxSq = radiusM * radiusM;
  const sepM = Math.max(800, radiusM * 2.5);
  const hits = [];

  for (const piece of pieces) {
    if (!piece || piece.length < 2) continue;
    let minLon = Infinity, maxLon = -Infinity, minLat = Infinity, maxLat = -Infinity;
    for (let i = 0; i < piece.length; i++) {
      const px = piece[i][1], py = piece[i][2];
      if (px < minLon) minLon = px;
      if (px > maxLon) maxLon = px;
      if (py < minLat) minLat = py;
      if (py > maxLat) maxLat = py;
    }
    if (lon + dLon < minLon || lon - dLon > maxLon || lat + dLat < minLat || lat - dLat > maxLat) continue;

    let current = null;
    for (let j = 0; j < piece.length - 1; j++) {
      const [d0, x0, y0] = piece[j];
      const [d1, x1, y1] = piece[j + 1];
      if (lon + dLon < Math.min(x0, x1) || lon - dLon > Math.max(x0, x1) ||
          lat + dLat < Math.min(y0, y1) || lat - dLat > Math.max(y0, y1)) continue;
      const ax = (x0 - lon) * degLonM, ay = (y0 - lat) * degLatM;
      const dx = (x1 - x0) * degLonM, dy = (y1 - y0) * degLatM;
      const lenSq = dx * dx + dy * dy;
      const f = lenSq > 1e-9 ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / lenSq)) : 0;
      const rx = ax + f * dx, ry = ay + f * dy;
      const distSq = rx * rx + ry * ry;
      if (distSq > maxSq) continue;
      const atM = d0 + f * (d1 - d0);
      const hitLon = x0 + f * (x1 - x0);
      const hitLat = y0 + f * (y1 - y0);
      const bearing = lenSq > 1e-9 ? ((Math.atan2(dx, dy) * 180 / Math.PI) + 360) % 360 : 0;
      const distM = Math.sqrt(distSq);
      if (current && Math.abs(atM - current.atM) <= sepM) {
        if (distM < current.distM) current = {distM, atM, bearing, hitLon, hitLat};
      } else {
        if (current) hits.push(current);
        current = {distM, atM, bearing, hitLon, hitLat};
      }
    }
    if (current) hits.push(current);
  }
  return hits;
}

// Invert a space-time modeled curve [[sec, atM], ...] to exact pass time(s) at distance atM.
function solveCurvePass(curve, atM) {
  if (!curve || curve.length < 2) return [];
  const results = [];
  for (let i = 0; i < curve.length - 1; i++) {
    const [tA, dA] = curve[i];
    const [tB, dB] = curve[i + 1];
    if (dA == null || dB == null || tB <= tA) continue;
    if (dA === dB) {
      if (Math.abs(atM - dA) <= 35) {
        results.push({passSec: tA, dwellEndSec: tB, speedKmh: 0, stopped: true});
      }
      continue;
    }
    const lo = Math.min(dA, dB), hi = Math.max(dA, dB);
    if (atM < lo - 1e-4 || atM > hi + 1e-4) continue;
    const f = Math.max(0, Math.min(1, (atM - dA) / (dB - dA)));
    const passSec = tA + f * (tB - tA);
    const speedKmh = (Math.abs(dB - dA) / (tB - tA)) * 3.6;
    results.push({passSec, dwellEndSec: null, speedKmh, stopped: false});
  }
  return results;
}

// Closed-form inverse of displayMotion(leg, t) from web/train-render.js.
function solveDisplayPass(startSec, endSec, lengthM, atM) {
  const duration = endSec - startSec;
  if (!(duration > 0) || !(lengthM > 0) || atM < -1 || atM > lengthM + 1) return null;
  const clampedAt = Math.max(0, Math.min(lengthM, atM));
  const ramp = Math.min(60, duration / 4);
  const cruise = lengthM / (duration - ramp);
  const dRamp = 0.5 * cruise * ramp;
  let elapsed, speedKmh;
  if (ramp > 0 && clampedAt < dRamp) {
    elapsed = Math.sqrt((2 * ramp * clampedAt) / cruise);
    speedKmh = 3.6 * cruise * (elapsed / ramp);
  } else if (ramp > 0 && clampedAt > lengthM - dRamp) {
    const left = Math.sqrt((2 * ramp * (lengthM - clampedAt)) / cruise);
    elapsed = duration - left;
    speedKmh = 3.6 * cruise * (left / ramp);
  } else {
    elapsed = clampedAt / cruise + ramp / 2;
    speedKmh = 3.6 * cruise;
  }
  return {passSec: startSec + elapsed, speedKmh, stopped: false};
}

function extractHitsFromEntries(entries, {lon, lat, radiusM, startMs, endMs}) {
  const out = [];
  for (const entry of entries) {
    const projections = projectPointToPieces(entry.pieces, lon, lat, radiusM);
    if (!projections.length) continue;
    const {rowType, row, midnight} = entry;
    if (rowType === 0) {
      const curve = row[3];
      const arrivals = row[6] || [];
      const flags = row[8] || 0;
      for (const proj of projections) {
        for (const solved of solveCurvePass(curve, proj.atM)) {
          const passTimeMs = midnight + solved.passSec * 1000;
          if (passTimeMs < startMs || passTimeMs > endMs) continue;
          const nextArrival = arrivals.find(([arrSec]) => arrSec > solved.passSec + 1);
          out.push({
            id: entry.id,
            number: typeof activeRunNumber === 'function' ? activeRunNumber(entry, solved.passSec) : entry.number,
            destination: entry.destination || '',
            serviceDate: entry.serviceDate,
            passTimeMs,
            passSec: solved.passSec,
            distM: proj.distM,
            speedKmh: solved.speedKmh,
            stopped: solved.stopped,
            bearing: proj.bearing,
            dirLabel: bearingToCompass(proj.bearing),
            nextStop: nextArrival ? nextArrival[1] : '',
            osmRouted: Boolean(flags & 2),
            directedTrack: Boolean(flags & 1),
            estimated: false,
            hitLon: proj.hitLon,
            hitLat: proj.hitLat
          });
        }
      }
    } else if (rowType === 1) {
      const legStart = row[4], legEnd = row[5], legLen = row[7];
      const nextStop = row[9] || '';
      const flags = row[10] || 0;
      for (const proj of projections) {
        const solved = solveDisplayPass(legStart, legEnd, legLen, proj.atM);
        if (!solved) continue;
        const passTimeMs = midnight + solved.passSec * 1000;
        if (passTimeMs < startMs || passTimeMs > endMs) continue;
        out.push({
          id: entry.id,
          number: typeof activeRunNumber === 'function' ? activeRunNumber(entry, solved.passSec) : entry.number,
          destination: entry.destination || '',
          serviceDate: entry.serviceDate,
          passTimeMs,
          passSec: solved.passSec,
          distM: proj.distM,
          speedKmh: solved.speedKmh,
          stopped: false,
          bearing: proj.bearing,
          dirLabel: bearingToCompass(proj.bearing),
          nextStop,
          osmRouted: Boolean(flags & 2),
          directedTrack: Boolean(flags & 1),
          estimated: true,
          hitLon: proj.hitLon,
          hitLat: proj.hitLat
        });
      }
    }
  }
  return out;
}

function dedupePassHits(hits) {
  const sorted = [...hits].sort((a, b) => a.passTimeMs - b.passTimeMs || a.distM - b.distM);
  const byRun = new Map();
  const kept = [];
  for (const hit of sorted) {
    const runKey = `${hit.id}/${hit.serviceDate}`;
    let group = byRun.get(runKey);
    if (!group) {
      group = [];
      byRun.set(runKey, group);
    }
    const duplicateIdx = group.findIndex(prev => Math.abs(prev.passTimeMs - hit.passTimeMs) <= 180000);
    if (duplicateIdx === -1) {
      group.push(hit);
      kept.push(hit);
    } else {
      const prev = group[duplicateIdx];
      const preferNew = (prev.estimated && !hit.estimated) ||
        (prev.estimated === hit.estimated && prev.stopped && !hit.stopped) ||
        (prev.estimated === hit.estimated && prev.stopped === hit.stopped && hit.distM < prev.distM);
      if (preferNew) {
        const kIdx = kept.indexOf(prev);
        if (kIdx >= 0) kept[kIdx] = hit;
        group[duplicateIdx] = hit;
      }
    }
  }
  kept.sort((a, b) => a.passTimeMs - b.passTimeMs || a.number.localeCompare(b.number));
  return kept;
}

function spotterCirclePolygon(lon, lat, radiusM, toMapFn) {
  const rad = Math.PI / 180;
  const dLat = radiusM / 111194.9266;
  const dLon = dLat / Math.max(0.15, Math.cos(lat * rad));
  const ring = [];
  const steps = 48;
  for (let i = 0; i <= steps; i++) {
    const ang = (i / steps) * Math.PI * 2;
    const pt = [lon + Math.cos(ang) * dLon, lat + Math.sin(ang) * dLat];
    ring.push(toMapFn ? toMapFn(pt) : pt);
  }
  return ring;
}

if (typeof document !== 'undefined') {
  window.railSpotter = (() => {
    const sourceId = 'spotter-overlay';
    const fillLayerId = 'spotter-radius-fill';
    const ringLayerId = 'spotter-radius-ring';
    const pinLayerId = 'spotter-pin';
    const emptyGeo = () => ({type: 'FeatureCollection', features: []});

    let picking = false;
    let activeSpot = null; // {lon, lat, radiusM, trackName, windowId, classFilter}
    let scanController = null;
    let controlButton = null;
    let pickBanner = null;
    let lastHits = [];
    let lastDayMidnight = NaN;
    let lastScannedDate = '';
    let lastNextKey = '';
    let scanState = {running: false, done: 0, total: 0, error: ''};

    function isFastHit(hit) {
      return typeof isFastTrainNumber === 'function'
        ? isFastTrainNumber(hit.number)
        : /^[GTKDC]/i.test(hit.number);
    }

    function ensureOverlayLayers() {
      if (!map || document.body?.dataset.mapReady !== 'true' || map.getSource(sourceId)) return;
      map.addSource(sourceId, {type: 'geojson', data: emptyGeo()});
      map.addLayer({
        id: fillLayerId,
        type: 'fill',
        source: sourceId,
        filter: ['==', '$type', 'Polygon'],
        paint: {'fill-color': '#0ea5e9', 'fill-opacity': 0.12}
      });
      map.addLayer({
        id: ringLayerId,
        type: 'line',
        source: sourceId,
        filter: ['==', '$type', 'Polygon'],
        paint: {'line-color': '#0284c7', 'line-width': 2, 'line-dasharray': [2.5, 2]}
      });
      map.addLayer({
        id: pinLayerId,
        type: 'circle',
        source: sourceId,
        filter: ['==', '$type', 'Point'],
        paint: {
          'circle-radius': 7,
          'circle-color': '#f59e0b',
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 2.5
        }
      });
      if (typeof themeControl !== 'undefined') themeControl.applyToMap(map);
    }

    function renderOverlay() {
      if (!map) return;
      ensureOverlayLayers();
      const src = map.getSource(sourceId);
      if (!src) return;
      if (!activeSpot) {
        src.setData(emptyGeo());
        return;
      }
      const {lon, lat, radiusM} = activeSpot;
      const ring = spotterCirclePolygon(lon, lat, radiusM, toMapCoordinates);
      const center = toMapCoordinates([lon, lat]);
      src.setData({
        type: 'FeatureCollection',
        features: [
          {type: 'Feature', properties: {}, geometry: {type: 'Polygon', coordinates: [ring]}},
          {type: 'Feature', properties: {}, geometry: {type: 'Point', coordinates: center}}
        ]
      });
    }

    function syncControlButton() {
      if (!controlButton) return;
      controlButton.dataset.state = picking ? 'picking' : activeSpot ? 'active' : 'off';
      controlButton.setAttribute('aria-pressed', String(picking || Boolean(activeSpot)));
      controlButton.title = picking
        ? '点击地图设置拍车点（再次点击取消）'
        : activeSpot ? '实景拍车点已激活（点击重选位置）' : '实景拍车点：点击地图任意轨道查当天过车表';
    }

    function hidePickBanner() {
      if (pickBanner) pickBanner.hidden = true;
    }

    function showPickBanner() {
      if (!pickBanner) {
        pickBanner = document.querySelector('#spotter-pick-banner');
      }
      if (!pickBanner) return;
      pickBanner.replaceChildren();
      el('span', '点击地图任意轨道设置拍车点', pickBanner);
      const gpsBtn = action(pickBanner, '用当前 GPS', () => useCurrentGpsForSpot(), 'spotter-banner-btn');
      gpsBtn.title = '使用浏览器本地 GPS 位置作为拍车点';
      const cancelBtn = action(pickBanner, '取消', () => setPicking(false), 'spotter-banner-cancel');
      cancelBtn.setAttribute('aria-label', '取消拍车选点');
      pickBanner.hidden = false;
    }

    function setPicking(on) {
      picking = Boolean(on);
      if (map?.getCanvas?.()) {
        map.getCanvas().style.cursor = picking ? 'crosshair' : '';
      }
      if (picking) {
        if (typeof matchMedia === 'function' && matchMedia('(max-width:680px)').matches &&
            typeof setPanelWindow === 'function') {
          setPanelWindow('closed');
        }
        showPickBanner();
      } else {
        hidePickBanner();
      }
      syncControlButton();
    }

    function useCurrentGpsForSpot() {
      setPicking(false);
      const pos = typeof gpsLocate !== 'undefined' ? gpsLocate.position : null;
      if (pos) {
        void openSpot(pos.lon, pos.lat, activeSpot?.radiusM || 350, {trackName: '当前 GPS 位置', focusView: true, fromGps: true});
        return;
      }
      if (typeof gpsLocate !== 'undefined') {
        const locateBtn = document.querySelector('#gps-locate');
        if (locateBtn && gpsLocate.state === 'off') locateBtn.click();
        const unsubscribe = gpsLocate.onUpdate(() => {
          const fix = gpsLocate.position;
          if (fix) {
            unsubscribe();
            void openSpot(fix.lon, fix.lat, activeSpot?.radiusM || 350, {trackName: '当前 GPS 位置', focusView: true, fromGps: true});
          } else if (gpsLocate.state === 'off') {
            unsubscribe();
          }
        });
      }
    }

    function resolveWindowBounds(windowId, dateStr) {
      const dayMid = liveTimeline.midnight(dateStr);
      if (windowId === 'around') {
        const curSec = Math.max(0, Math.min(86400, Math.round((liveTimeline.time() - dayMid) / 1000)));
        const startSec = Math.max(0, curSec - 3600);
        const endSec = Math.min(86400, curSec + 3600);
        return {startSec, endSec};
      }
      const def = SPOTTER_WINDOWS.find(w => w.id === windowId) || SPOTTER_WINDOWS[0];
      return {startSec: def.startSec ?? 0, endSec: def.endSec ?? 86400};
    }

    function renderPanelBody() {
      if (!activeSpot) return;
      const body = document.querySelector('#spotter-body');
      if (!body) return;
      body.replaceChildren();

      const {lon, lat, radiusM, trackName, windowId, classFilter, fromGps} = activeSpot;
      const dateStr = liveTimeline.iso(liveTimeline.time()).slice(0, 10);

      const meta = el('div', null, body, 'spotter-meta');
      const titleText = trackName ? `${trackName} · ` : '';
      el('span', `${titleText}${lat.toFixed(4)}°N, ${lon.toFixed(4)}°E · ${dateStr}`, meta);
      if (fromGps) {
        el('div', '本地 GPS 点位 · 坐标未写入地址栏，防止误泄位置', body, 'spotter-privacy-note');
      }

      const quickActions = el('div', null, body, 'spotter-actions');
      action(quickActions, '重选点位', () => setPicking(true));
      action(quickActions, '当前 GPS', () => useCurrentGpsForSpot());
      if (fromGps) {
        action(quickActions, '写入分享链接', () => {
          if (!activeSpot) return;
          activeSpot.fromGps = false;
          syncSpotShare();
          renderPanelBody();
        });
      }
      const satBtn = document.querySelector('#satellite-basemap');
      if (satBtn && !satBtn.disabled) {
        action(quickActions, satBtn.getAttribute('aria-pressed') === 'true' ? '切回铁路图' : '卫星对照', () => {
          const target = satBtn.getAttribute('aria-pressed') === 'true'
            ? document.querySelector('#fast-basemap') : satBtn;
          target?.click();
          renderPanelBody();
        });
      }

      const rRow = el('div', null, body, 'spotter-chip-row');
      rRow.setAttribute('role', 'group');
      rRow.setAttribute('aria-label', '探测半径');
      el('span', '半径', rRow, 'spotter-row-label');
      for (const r of SPOTTER_RADII) {
        const b = action(rRow, `${r}m`, () => {
          if (activeSpot.radiusM === r) return;
          activeSpot.radiusM = r;
          renderOverlay();
          syncSpotShare();
          void runScan();
        }, 'spotter-chip');
        b.setAttribute('aria-pressed', String(radiusM === r));
      }

      const wRow = el('div', null, body, 'spotter-chip-row');
      wRow.setAttribute('role', 'group');
      wRow.setAttribute('aria-label', '扫描时段');
      el('span', '时段', wRow, 'spotter-row-label');
      for (const win of SPOTTER_WINDOWS) {
        const b = action(wRow, win.label, () => {
          if (activeSpot.windowId === win.id) return;
          activeSpot.windowId = win.id;
          syncSpotShare();
          void runScan();
        }, 'spotter-chip');
        b.setAttribute('aria-pressed', String(windowId === win.id));
      }

      const fRow = el('div', null, body, 'spotter-chip-row');
      fRow.setAttribute('role', 'group');
      fRow.setAttribute('aria-label', '车种筛选');
      el('span', '筛选', fRow, 'spotter-row-label');
      for (const [fid, flabel] of [['all', '全部'], ['fast', '动车组'], ['conv', '普速']]) {
        const b = action(fRow, flabel, () => {
          activeSpot.classFilter = fid;
          renderPanelBody();
        }, 'spotter-chip');
        b.setAttribute('aria-pressed', String(classFilter === fid));
      }

      const filtered = lastHits.filter(hit => {
        if (classFilter === 'fast') return isFastHit(hit);
        if (classFilter === 'conv') return !isFastHit(hit);
        return true;
      });

      const status = el('div', null, body, 'spotter-status');
      const nowMs = liveTimeline.time();
      let nextRowEl = null;
      if (scanState.error) {
        status.textContent = `扫描失败：${scanState.error}`;
      } else if (scanState.running) {
        const pct = scanState.total ? Math.round((scanState.done / scanState.total) * 100) : 0;
        status.textContent = `正在扫描轨道时空切片… ${pct}%（已发现 ${filtered.length} 趟）`;
      } else if (!filtered.length) {
        status.textContent = `当前半径 ${radiusM} m 与时段内未检出过车，可放大半径或切换时段。`;
      } else {
        const upcoming = filtered.filter(h => h.passTimeMs >= nowMs - 15000);
        el('span', `共 ${filtered.length} 趟过车（后续待过 ${upcoming.length} 趟）`, status);
        if (upcoming.length) {
          const nextClock = formatSpotClock(upcoming[0].passTimeMs, lastDayMidnight).slice(0, 5);
          action(status, `定位下一趟 ${nextClock} ↓`, () => {
            nextRowEl?.scrollIntoView({block: 'center', behavior: 'smooth'});
          }, 'spotter-jump-next');
        }
      }

      if (!filtered.length) return;

      const list = el('div', null, body, 'spotter-list');
      let markedNext = false;
      lastNextKey = '';
      for (const hit of filtered) {
        const isPast = hit.passTimeMs < nowMs - 15000;
        const isNext = !isPast && !markedNext;
        if (isNext) {
          markedNext = true;
          lastNextKey = `${hit.id}/${hit.serviceDate}/${Math.round(hit.passTimeMs)}`;
        }
        const rowEl = el('div', null, list, 'spotter-row' + (isNext ? ' is-next' : isPast ? ' is-past' : ''));
        if (isNext) nextRowEl = rowEl;
        const mainBtn = action(rowEl, null, () => {
          liveTimeline.playAt(hit.passTimeMs - 8000, 1);
          if (map) {
            map.easeTo({
              center: toMapCoordinates([hit.hitLon, hit.hitLat]),
              zoom: Math.max(map.getZoom(), 15.2),
              duration: 450
            });
          }
          if (typeof matchMedia === 'function' && matchMedia('(max-width:680px)').matches) {
            setPanelWindow('closed');
          }
        }, 'spotter-row-main');
        mainBtn.title = '跳至该车通过前 8 秒并 1× 播放';

        const timeBox = el('div', null, mainBtn, 'spotter-time');
        el('strong', formatSpotClock(hit.passTimeMs, lastDayMidnight), timeBox);
        if (isNext) el('small', '即将通过', timeBox, 'spotter-next-tag');

        const infoBox = el('div', null, mainBtn, 'spotter-info');
        const headLine = el('div', null, infoBox, 'spotter-head');
        const badge = el('span', hit.number, headLine, 'spotter-badge');
        badge.style.setProperty('--spot-ink', trainClasses[hit.number[0]]?.[1] || ordinaryTrainColor);
        const targetLabel = hit.nextStop ? `→ ${hit.nextStop}` : hit.destination ? `终到 ${hit.destination}` : '';
        if (targetLabel) el('span', targetLabel, headLine, 'spotter-dest');

        const subParts = [
          hit.dirLabel,
          hit.stopped ? '停站' : `${Math.round(hit.speedKmh)} km/h`,
          `${Math.round(hit.distM)}m`,
          hit.osmRouted ? (hit.directedTrack ? 'OSM双线' : 'OSM单线') : '回退'
        ].filter(Boolean);
        el('small', subParts.join(' · '), infoBox, 'spotter-sub');

        const detailBtn = action(rowEl, '详情', () => {
          void showTrip(hit.id, hit.serviceDate, 'region', false);
        }, 'spotter-detail-btn');
        detailBtn.setAttribute('aria-label', `查看 ${hit.number} 列车详情`);
      }
    }

    function syncSpotShare() {
      if (!activeSpot) return;
      const dateStr = liveTimeline.iso(liveTimeline.time()).slice(0, 10);
      const title = `实景拍车点${activeSpot.trackName ? ' · ' + activeSpot.trackName : ''}${pageBrandSuffix}`;
      const selection = buildSpotShareSelection(activeSpot, dateStr);
      if (!selection) {
        syncShareState(null, title, {keepSpot: true});
        return;
      }
      syncShareState(selection, title);
    }

    async function runScan() {
      if (!activeSpot) return;
      if (scanController) scanController.abort();
      scanController = new AbortController();
      const {signal} = scanController;
      const dateStr = liveTimeline.iso(liveTimeline.time()).slice(0, 10);
      lastScannedDate = dateStr;
      const {startSec, endSec} = resolveWindowBounds(activeSpot.windowId, dateStr);
      lastDayMidnight = liveTimeline.midnight(dateStr);
      const startMs = lastDayMidnight + startSec * 1000;
      const endMs = lastDayMidnight + endSec * 1000;
      lastHits = [];
      scanState = {running: true, done: 0, total: 0, error: ''};
      renderPanelBody();

      const rawHits = [];
      let lastPaint = 0;
      try {
        await spaceTime.loadSpotRange({
          lon: activeSpot.lon,
          lat: activeSpot.lat,
          radiusM: activeSpot.radiusM,
          dateStr,
          startSec,
          endSec,
          signal,
          onChunk({done, total, entries}) {
            if (signal.aborted) return;
            const found = extractHitsFromEntries(entries, {
              lon: activeSpot.lon,
              lat: activeSpot.lat,
              radiusM: activeSpot.radiusM,
              startMs,
              endMs
            });
            if (found.length) rawHits.push(...found);
            scanState = {running: true, done, total, error: ''};
            const nowP = performance.now();
            if (done === total || nowP - lastPaint >= 180) {
              lastPaint = nowP;
              lastHits = dedupePassHits(rawHits);
              renderPanelBody();
            }
          }
        });
        if (!signal.aborted) {
          lastHits = dedupePassHits(rawHits);
          scanState = {running: false, done: scanState.total, total: scanState.total, error: ''};
          renderPanelBody();
        }
      } catch (err) {
        if (!signal.aborted) {
          scanState = {running: false, done: 0, total: 0, error: err?.message || '读取失败'};
          renderPanelBody();
        }
      }
    }

    async function openSpot(lon, lat, radiusM = 350, opts = {}) {
      setPicking(false);
      clearStationHighlight();
      liveTimeline.detachTrip();
      ++panelVersion;
      route = {type: 'FeatureCollection', features: []};
      refreshRoute();

      activeSpot = {
        lon,
        lat,
        radiusM: Math.max(25, Math.min(2000, Math.round(radiusM))),
        trackName: opts.trackName || '',
        windowId: opts.windowId || 'all',
        classFilter: 'all',
        fromGps: Boolean(opts.fromGps)
      };
      syncSpotShare();
      section('实景拍车点', true);
      const body = el('div', null, panel, 'spotter-body');
      body.id = 'spotter-body';
      liveTimeline.attachBoard?.(body, time => {
        if (!activeSpot || !body.isConnected) return;
        const dateNow = liveTimeline.iso(time).slice(0, 10);
        if (lastScannedDate && dateNow !== lastScannedDate) {
          syncSpotShare();
          void runScan();
          return;
        }
        if (scanState.running || !lastHits.length) return;
        const nextHit = lastHits.find(h => {
          if (activeSpot.classFilter === 'fast' && !isFastHit(h)) return false;
          if (activeSpot.classFilter === 'conv' && isFastHit(h)) return false;
          return h.passTimeMs >= time - 15000;
        });
        const nextKey = nextHit ? `${nextHit.id}/${nextHit.serviceDate}/${Math.round(nextHit.passTimeMs)}` : '';
        if (nextKey !== lastNextKey) {
          renderPanelBody();
        }
      });
      setPanelWindow('info');
      renderOverlay();
      syncControlButton();
      if (opts.focusView && map) {
        map.easeTo({
          center: toMapCoordinates([lon, lat]),
          zoom: Math.max(map.getZoom(), 15.2),
          padding: mapPadding(),
          duration: 450
        });
      }
      await runScan();
    }

    function openFromParam(raw, serviceDate, focusView = true) {
      const parsed = parseSpotParam(raw);
      if (!parsed) return false;
      if (serviceDate) {
        const curMs = liveTimeline.time();
        const curDay = liveTimeline.iso(curMs).slice(0, 10);
        if (curDay !== serviceDate) {
          const secOfDay = (curMs - liveTimeline.midnight(curDay)) / 1000;
          liveTimeline.jump(liveTimeline.midnight(serviceDate) + Math.max(0, secOfDay) * 1000);
        }
      }
      void openSpot(parsed.lon, parsed.lat, parsed.radiusM, {focusView, windowId: parsed.windowId});
      return true;
    }

    function handleMapClick(event) {
      if (!picking) return false;
      const [lon, lat] = fromMapCoordinates(event.lngLat.lng, event.lngLat.lat);
      let trackName = '';
      try {
        const railLayers = map.getStyle().layers
          .filter(l => l['source-layer'] === 'rail' || l.source === 'rail-detail')
          .map(l => l.id);
        const hit = map.queryRenderedFeatures(event.point, {layers: railLayers})
          .find(f => f.properties?.rail || f.properties?.['name:zh']);
        if (hit) trackName = hit.properties.rail || hit.properties['name:zh'] || '';
      } catch {}
      void openSpot(lon, lat, activeSpot?.radiusM || 350, {trackName, focusView: map.getZoom() < 13});
      return true;
    }

    function clear() {
      if (scanController) {
        scanController.abort();
        scanController = null;
      }
      setPicking(false);
      if (!activeSpot) return;
      activeSpot = null;
      lastHits = [];
      renderOverlay();
      syncControlButton();
    }

    function jumpToLandmark(landmark) {
      clearMapSelection(false);
      if (map) {
        map.flyTo({
          center: toMapCoordinates([landmark.lon, landmark.lat]),
          zoom: landmark.zoom,
          duration: 650
        });
      }
      setPanelWindow('closed');
      syncShareState(null, `${landmark.name}${pageBrandSuffix}`);
      try {
        const url = new URL(location.href);
        url.searchParams.set('view', `${landmark.lon.toFixed(5)},${landmark.lat.toFixed(5)},${landmark.zoom}`);
        if (url.href !== location.href) history.replaceState(null, '', url);
      } catch {}
    }

    function mountShowcaseStrip() {
      const strip = document.querySelector('#showcase-strip');
      if (!strip || strip.dataset.mounted === 'true') return;
      strip.dataset.mounted = 'true';
      const head = el('div', null, strip, 'showcase-head');
      el('span', '精选枢纽', head, 'showcase-title');
      action(head, '选点拍车', () => setPicking(true), 'showcase-spot-btn');
      const grid = el('div', null, strip, 'showcase-grid');
      for (const lm of SHOWCASE_LANDMARKS) {
        const btn = action(grid, lm.name, () => jumpToLandmark(lm), 'showcase-chip');
        btn.dataset.landmark = lm.id;
      }
    }

    const control = {
      onAdd() {
        const container = document.createElement('div');
        container.className = 'mapboxgl-ctrl mapboxgl-ctrl-group spotter-ctrl';
        controlButton = document.createElement('button');
        controlButton.id = 'spotter-toggle';
        controlButton.type = 'button';
        controlButton.className = 'spotter-ctrl-button';
        controlButton.setAttribute('aria-label', '实景拍车点');
        controlButton.innerHTML =
          '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
          '<path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/>' +
          '<circle cx="12" cy="13" r="4"/>' +
          '</svg>';
        controlButton.onclick = () => {
          if (picking) setPicking(false);
          else setPicking(true);
        };
        syncControlButton();
        container.append(controlButton);
        return container;
      },
      onRemove() {
        clear();
        controlButton = null;
      }
    };

    function install() {
      ensureOverlayLayers();
      mountShowcaseStrip();
      document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && picking) {
          event.preventDefault();
          setPicking(false);
        }
      });
    }

    return {
      control,
      install,
      clear,
      openSpot,
      openFromParam,
      handleMapClick,
      setPicking,
      jumpToLandmark,
      get picking() { return picking; },
      get active() { return activeSpot ? {...activeSpot} : null; },
      get hits() { return lastHits; },
      landmarks: SHOWCASE_LANDMARKS
    };
  })();
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    SPOTTER_RADII,
    SPOTTER_WINDOWS,
    SHOWCASE_LANDMARKS,
    bearingToCompass,
    formatSpotClock,
    parseSpotParam,
    formatSpotParam,
    buildSpotShareSelection,
    projectPointToPieces,
    solveCurvePass,
    solveDisplayPass,
    extractHitsFromEntries,
    dedupePassHits,
    spotterCirclePolygon
  };
}
