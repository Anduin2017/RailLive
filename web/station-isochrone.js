'use strict';

// Station Direct-Train Isochrone Reachability Wave (#6):
// Scans real scheduled outbound trains from any station using existing /api/station,
// /api/station-calendar, and /api/trip endpoints, lighting up reachable cities across China
// by shortest scheduled travel duration (<=1h / <=2h / <=4h / <=8h / 8h+ overnight).
// Pure planners and aggregators are exported via module.exports for Node unit testing.

const ISOCHRONE_BANDS = [
  {id: '1h', maxSec: 3600, label: '≤1h', color: '#10b981'},
  {id: '2h', maxSec: 7200, label: '≤2h', color: '#0ea5e9'},
  {id: '4h', maxSec: 14400, label: '≤4h', color: '#f59e0b'},
  {id: '8h', maxSec: 28800, label: '≤8h', color: '#f97316'},
  {id: 'overnight', maxSec: Infinity, label: '8h+', color: '#a855f7'}
];

const ISO_PREFIX_RANK = {G: 0, C: 1, D: 2, S: 3, T: 4, K: 5, Z: 6, N: 7, V: 8, Y: 9};

function parseIsoSec(raw) {
  const m = /^(\d+):([0-5]\d):([0-5]\d)$/.exec(raw ?? '');
  if (!m) return null;
  return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
}

function classifyIsochroneBand(durationSec) {
  if (!Number.isFinite(durationSec) || durationSec < 0) return ISOCHRONE_BANDS[4];
  for (const band of ISOCHRONE_BANDS) {
    if (durationSec <= band.maxSec) return band;
  }
  return ISOCHRONE_BANDS[4];
}

function formatCompactDuration(sec) {
  if (!Number.isFinite(sec) || sec <= 0) return '—';
  const totalMin = Math.max(1, Math.round(sec / 60));
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  if (!h) return `${m}m`;
  return m ? `${h}h${String(m).padStart(2, '0')}m` : `${h}h`;
}

function formatZhDuration(sec) {
  if (!Number.isFinite(sec) || sec <= 0) return '—';
  const totalMin = Math.max(1, Math.round(sec / 60));
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  if (!h) return `${m} 分钟`;
  return m ? `${h} 小时 ${m} 分钟` : `${h} 小时`;
}

function isIsochroneFastTrain(number, serviceDate = '') {
  if (typeof isFastTrainNumber === 'function') {
    return isFastTrainNumber(number, serviceDate);
  }
  const lead = String(number || '').trim().toUpperCase()[0] || '';
  return lead === 'G' || lead === 'D' || lead === 'C' || lead === 'S';
}

// Pick a compact, high-coverage set of outbound representative trips so even giant hubs
// uncover both fastest direct express corridors and intermediate stations within ~1-2s.
function selectIsochroneRepresentativeTrips(stationTrains, originName, activeServices = null, maxTrips = 100) {
  if (!Array.isArray(stationTrains) || !stationTrains.length) return [];
  const allOutbound = stationTrains.filter(tr =>
    tr && tr.id && tr.departure && tr.destination && tr.destination !== originName
  );
  if (!allOutbound.length) return [];

  let pool = allOutbound;
  if (activeServices && activeServices.size > 0) {
    const activeOnly = allOutbound.filter(tr => activeServices.has(tr.service));
    if (activeOnly.length > 0) pool = activeOnly;
  }

  const byDest = new Map();
  for (const tr of pool) {
    const dest = tr.destination;
    if (!byDest.has(dest)) byDest.set(dest, []);
    byDest.get(dest).push(tr);
  }

  const rankOf = tr => {
    const lead = String(tr.number || '')[0] || '';
    return ISO_PREFIX_RANK[lead] ?? 12;
  };

  // Round-robin across unique destinations: first pass takes the fastest-tier train to each
  // destination, second pass takes a complementary slower/higher-sequence train to catch local stops.
  const firstPass = [];
  const secondPass = [];
  const destList = [...byDest.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));

  for (const [, list] of destList) {
    const sortedFast = [...list].sort((a, b) =>
      rankOf(a) - rankOf(b) || (a.sequence || 0) - (b.sequence || 0) || a.id.localeCompare(b.id)
    );
    const primary = sortedFast[0];
    firstPass.push(primary);

    if (list.length > 1) {
      const sortedAlt = [...list]
        .filter(tr => tr.id !== primary.id)
        .sort((a, b) =>
          (rankOf(b) !== rankOf(primary) ? 0 : 1) - (rankOf(a) !== rankOf(primary) ? 0 : 1) ||
          (b.sequence || 0) - (a.sequence || 0) ||
          a.id.localeCompare(b.id)
        );
      if (sortedAlt.length) secondPass.push(sortedAlt[0]);
    }
  }

  const seenIds = new Set();
  const selected = [];
  for (const tr of [...firstPass, ...secondPass]) {
    if (seenIds.has(tr.id)) continue;
    seenIds.add(tr.id);
    selected.push(tr);
    if (selected.length >= maxTrips) break;
  }
  return selected;
}

// Merge one fetched trip record into the station reachability map (keyed by destination name).
function mergeTripIntoReachMap(reachMap, originName, trip, serviceDate = '', toMapFn = null) {
  if (!reachMap || !trip?.stops?.length) return 0;
  const stops = trip.stops;
  const originIdx = stops.findIndex(s => s && s.name === originName && s.departure);
  if (originIdx < 0) return 0;
  const dep0 = parseIsoSec(stops[originIdx].departure);
  if (dep0 === null) return 0;

  const convert = typeof toMapFn === 'function'
    ? toMapFn
    : (typeof toMapCoordinates === 'function' ? toMapCoordinates : p => p);
  const number = typeof formatTrainNumbers === 'function' ? formatTrainNumbers(trip) : (trip.number || '');
  const fast = isIsochroneFastTrain(trip.number || number, serviceDate);
  const depClock = stops[originIdx].departure.slice(0, 5);
  let touched = 0;

  for (let i = originIdx + 1; i < stops.length; i++) {
    const st = stops[i];
    if (!st || !st.name || st.name === originName) continue;
    const rawArr = st.arrival || st.departure;
    const arrSec = parseIsoSec(rawArr);
    if (arrSec === null) continue;
    const durSec = arrSec - dep0;
    if (!(durSec > 0) || durSec > 72 * 3600) continue;

    let coord = null;
    if (Array.isArray(st.mapPosition) && st.mapPosition.length >= 2) {
      coord = st.mapPosition;
    } else if (Number.isFinite(st.lon) && Number.isFinite(st.lat) && (!st.coordinateQuality || st.coordinateQuality === 'reference')) {
      coord = convert([st.lon, st.lat]);
    }
    if (!coord) continue;

    const arrClock = typeof showTime === 'function' ? showTime(rawArr) : rawArr.slice(0, 5);
    const candidate = {
      tripId: trip.id,
      number,
      durationSec: durSec,
      depClock,
      arrClock,
      fast
    };

    const key = st.name;
    let entry = reachMap.get(key);
    if (!entry) {
      entry = {
        id: st.id || key,
        name: st.name,
        coord,
        minSec: durSec,
        fastSec: fast ? durSec : Infinity,
        convSec: fast ? Infinity : durSec,
        bestAny: candidate,
        bestFast: fast ? candidate : null,
        bestConv: fast ? null : candidate,
        tripIds: new Set([trip.id])
      };
      reachMap.set(key, entry);
      touched++;
    } else {
      entry.tripIds.add(trip.id);
      if (durSec < entry.minSec) {
        entry.minSec = durSec;
        entry.bestAny = candidate;
      }
      if (fast && durSec < entry.fastSec) {
        entry.fastSec = durSec;
        entry.bestFast = candidate;
      }
      if (!fast && durSec < entry.convSec) {
        entry.convSec = durSec;
        entry.bestConv = candidate;
      }
    }
  }
  return touched;
}

// Build Mapbox GeoJSON & band statistics for the active travel-time slider & class filter.
function buildIsochroneView(originInfo, reachMap, maxHours = 4, classFilter = 'all') {
  const maxSec = maxHours >= 13 ? Infinity : Math.max(1, maxHours) * 3600;
  const features = [];
  const bandCounts = {'1h': 0, '2h': 0, '4h': 0, '8h': 0, overnight: 0};
  let totalInClass = 0;
  let visibleCount = 0;
  let fastest = null;

  for (const entry of reachMap.values()) {
    const best = classFilter === 'fast'
      ? entry.bestFast
      : classFilter === 'conv'
        ? entry.bestConv
        : entry.bestAny;
    if (!best) continue;
    totalInClass++;
    if (best.durationSec > maxSec) continue;
    visibleCount++;
    const band = classifyIsochroneBand(best.durationSec);
    bandCounts[band.id]++;
    if (!fastest || best.durationSec < fastest.durationSec) {
      fastest = {name: entry.name, ...best};
    }
    features.push({
      type: 'Feature',
      geometry: {type: 'Point', coordinates: entry.coord},
      properties: {
        isOrigin: false,
        id: entry.id,
        name: entry.name,
        durationSec: best.durationSec,
        durationShort: formatCompactDuration(best.durationSec),
        durationZh: formatZhDuration(best.durationSec),
        label: `${entry.name} ${formatCompactDuration(best.durationSec)}`,
        bandId: band.id,
        color: band.color,
        tripId: best.tripId,
        trainNumber: best.number,
        depClock: best.depClock,
        arrClock: best.arrClock,
        trainCount: entry.tripIds.size
      }
    });
  }

  // Sort fastest first so closer cities render cleanly above dense distant clusters.
  features.sort((a, b) => b.properties.durationSec - a.properties.durationSec);
  if (originInfo?.coord) {
    features.push({
      type: 'Feature',
      geometry: {type: 'Point', coordinates: originInfo.coord},
      properties: {
        isOrigin: true,
        id: originInfo.id,
        name: originInfo.name,
        label: `${originInfo.name} · 起点`,
        durationSec: 0,
        color: '#10b981'
      }
    });
  }

  return {
    geojson: {type: 'FeatureCollection', features},
    stats: {totalInClass, visibleCount, bandCounts, fastest}
  };
}

if (typeof document !== 'undefined') {
  window.stationIsochrone = (() => {
    const SOURCE_ID = 'station-isochrone';
    const LAYERS = [
      'station-isochrone-halo',
      'station-isochrone-dot',
      'station-isochrone-origin',
      'station-isochrone-label'
    ];
    const stationReachCache = new Map(); // cacheKey -> {origin, reachMap, sampled, totalCandidates, complete}

    let active = false;
    let loadSeq = 0;
    let currentState = null;
    let maxHours = 4;
    let classFilter = 'all'; // 'all' | 'fast' | 'conv'
    let popup = null;

    function ensureLayers() {
      if (typeof map === 'undefined' || !map) return null;
      if (map.getSource(SOURCE_ID)) return map.getSource(SOURCE_ID);
      map.addSource(SOURCE_ID, {type: 'geojson', data: {type: 'FeatureCollection', features: []}});
      const dark = document.documentElement.dataset.theme === 'dark';

      map.addLayer({
        id: 'station-isochrone-halo',
        type: 'circle',
        source: SOURCE_ID,
        filter: ['==', ['get', 'isOrigin'], false],
        paint: {
          'circle-radius': ['interpolate', ['linear'], ['zoom'], 3.5, 8, 6, 13, 10, 17],
          'circle-color': ['get', 'color'],
          'circle-opacity': 0.26
        }
      });
      map.addLayer({
        id: 'station-isochrone-dot',
        type: 'circle',
        source: SOURCE_ID,
        filter: ['==', ['get', 'isOrigin'], false],
        paint: {
          'circle-radius': ['interpolate', ['linear'], ['zoom'], 3.5, 4, 6, 6.2, 10, 8],
          'circle-color': ['get', 'color'],
          'circle-stroke-width': 1.5,
          'circle-stroke-color': dark ? '#0d131a' : '#ffffff'
        }
      });
      map.addLayer({
        id: 'station-isochrone-origin',
        type: 'circle',
        source: SOURCE_ID,
        filter: ['==', ['get', 'isOrigin'], true],
        paint: {
          'circle-radius': 9,
          'circle-color': '#10b981',
          'circle-stroke-width': 3,
          'circle-stroke-color': '#ffffff'
        }
      });
      map.addLayer({
        id: 'station-isochrone-label',
        type: 'symbol',
        source: SOURCE_ID,
        minzoom: 4.5,
        layout: {
          'text-field': ['get', 'label'],
          'text-font': ['Noto Sans Regular'],
          'text-size': ['case', ['==', ['get', 'isOrigin'], true], 13, 11],
          'text-variable-anchor': ['top', 'bottom', 'left', 'right'],
          'text-radial-offset': 0.9,
          'text-padding': 2,
          'symbol-sort-key': ['get', 'durationSec']
        },
        paint: {
          'text-color': dark ? '#eef6fb' : '#132924',
          'text-halo-color': dark ? 'rgba(13, 19, 26, 0.92)' : 'rgba(255, 255, 255, 0.94)',
          'text-halo-width': 1.8
        }
      });
      return map.getSource(SOURCE_ID);
    }

    function removeLayers() {
      if (popup) {
        popup.remove();
        popup = null;
      }
      if (typeof map === 'undefined' || !map) return;
      for (const lid of [...LAYERS].reverse()) {
        if (map.getLayer(lid)) map.removeLayer(lid);
      }
      if (map.getSource(SOURCE_ID)) map.removeSource(SOURCE_ID);
    }

    function ensurePanel(container = null) {
      let panelEl = document.querySelector('#isochrone-panel');
      if (!panelEl) {
        panelEl = document.createElement('section');
        panelEl.id = 'isochrone-panel';
        panelEl.setAttribute('aria-label', '车站直达可达圈');
        panelEl.hidden = true;

        const head = el('div', null, panelEl, 'iso-head');
        el('strong', '直达可达圈', head, 'iso-title');
        el('span', '', head, 'iso-progress');
        const closeBtn = action(head, '×', () => close(), 'iso-close');
        closeBtn.setAttribute('aria-label', '关闭直达可达圈');

        const sliderRow = el('div', null, panelEl, 'iso-slider-row');
        const sliderLabel = el('label', '出行时长 ', sliderRow, 'iso-slider-label');
        sliderLabel.htmlFor = 'iso-hours-range';
        el('b', '4 小时内', sliderLabel, 'iso-hours-val');

        const slider = document.createElement('input');
        slider.type = 'range';
        slider.id = 'iso-hours-range';
        slider.className = 'iso-range';
        slider.min = '1';
        slider.max = '13';
        slider.step = '1';
        slider.value = String(maxHours);
        slider.setAttribute('aria-label', '最大直达旅行时长');
        slider.oninput = () => {
          maxHours = Number(slider.value);
          renderView();
        };
        sliderRow.append(slider);

        const filterRow = el('div', null, panelEl, 'iso-filters');
        filterRow.setAttribute('role', 'group');
        filterRow.setAttribute('aria-label', '可达圈车种筛选');
        for (const [id, label] of [['all', '全部直达'], ['fast', '动车组'], ['conv', '普速']]) {
          const b = action(filterRow, label, () => {
            classFilter = id;
            renderView();
          }, 'iso-chip');
          b.dataset.isoClass = id;
        }

        el('div', null, panelEl, 'iso-legend');
        el('p', '', panelEl, 'iso-summary');
      }

      if (container) {
        panelEl.className = 'isochrone-panel isochrone-inline';
        const closeBtn = panelEl.querySelector('.iso-close');
        if (closeBtn) closeBtn.hidden = true;
        if (panelEl.parentElement !== container) container.replaceChildren(panelEl);
      } else {
        panelEl.className = 'isochrone-panel';
        const closeBtn = panelEl.querySelector('.iso-close');
        if (closeBtn) closeBtn.hidden = false;
        if (panelEl.parentElement !== document.body) document.body.append(panelEl);
      }
      return panelEl;
    }

    function renderView() {
      const panelEl = document.querySelector('#isochrone-panel');
      if (!active || !currentState || !panelEl) return;
      const src = ensureLayers();
      const {geojson, stats} = buildIsochroneView(currentState.origin, currentState.reachMap, maxHours, classFilter);
      if (src) src.setData(geojson);

      const titleEl = panelEl.querySelector('.iso-title');
      if (titleEl) titleEl.textContent = `${currentState.origin.name} · 直达可达圈`;
      const progEl = panelEl.querySelector('.iso-progress');
      if (progEl) {
        progEl.textContent = currentState.complete
          ? `共 ${stats.totalInClass} 站`
          : `扫描中 ${currentState.sampled}/${currentState.totalCandidates}…`;
      }
      const hoursEl = panelEl.querySelector('.iso-hours-val');
      if (hoursEl) hoursEl.textContent = maxHours >= 13 ? '全直达' : `${maxHours} 小时内`;
      const rangeEl = panelEl.querySelector('#iso-hours-range');
      if (rangeEl && Number(rangeEl.value) !== maxHours) rangeEl.value = String(maxHours);

      for (const btn of panelEl.querySelectorAll('[data-iso-class]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.isoClass === classFilter));
      }

      const legendEl = panelEl.querySelector('.iso-legend');
      if (legendEl) {
        legendEl.replaceChildren();
        for (const band of ISOCHRONE_BANDS) {
          const item = el('span', null, legendEl, 'iso-band');
          const dot = el('i', null, item);
          dot.style.backgroundColor = band.color;
          el('span', `${band.label} ${stats.bandCounts[band.id]}`, item);
        }
      }

      const summaryEl = panelEl.querySelector('.iso-summary');
      if (summaryEl) {
        const scopeTxt = maxHours >= 13 ? '全网' : `${maxHours} 小时内`;
        if (!stats.visibleCount) {
          summaryEl.textContent = currentState.complete
            ? `${scopeTxt}暂无符合条件的直达车站，可调大时长滑块。`
            : '正在按真实时刻表逐圈点亮全国直达车站…';
        } else {
          const fastNote = stats.fastest
            ? ` · 最快 ${formatCompactDuration(stats.fastest.durationSec)} 抵${stats.fastest.name}（${stats.fastest.number}）`
            : '';
          summaryEl.textContent = `${scopeTxt}直达 ${stats.visibleCount} 站${fastNote} · 点击圆点查最快车次`;
        }
      }
    }

    async function open(station, container = null) {
      if (!station?.trains?.length) return;
      const coord = station.mapPosition || (hasPosition(station) && toMapCoordinates([station.lon, station.lat]));
      if (!coord) return;

      const seq = ++loadSeq;
      active = true;
      document.body.classList.add('isochrone-open');
      const panelEl = ensurePanel(container);
      panelEl.hidden = false;
      if (popup) {
        popup.remove();
        popup = null;
      }

      const dateStr = typeof liveTimeline !== 'undefined'
        ? liveTimeline.iso(liveTimeline.time()).slice(0, 10)
        : '';
      const cacheKey = `${station.id}@${dateStr}`;

      if (!container && typeof setPanelWindow === 'function' && matchMedia('(max-width:680px)').matches) {
        setPanelWindow('closed');
      }
      if (typeof map !== 'undefined' && map) {
        map.easeTo({
          center: coord,
          zoom: Math.min(map.getZoom(), 5.8),
          offset: [0, typeof mobileFocusShift === 'function' ? -mobileFocusShift() : 0],
          duration: 500
        });
      }

      const cached = stationReachCache.get(cacheKey);
      if (cached) {
        currentState = cached;
        renderView();
        return;
      }

      let activeServices = null;
      try {
        const cal = await get('/api/station-calendar/' + encodeURIComponent(station.id));
        if (seq !== loadSeq || !active) return;
        const horizon = typeof spaceTime !== 'undefined' ? spaceTime.horizon?.() : null;
        const projected = (horizon ? horizon.projectDate(dateStr) : dateStr).replaceAll('-', '');
        const set = new Set();
        for (const [svc, csv] of Object.entries(cal?.calendars || {})) {
          if (csv && csv.split(',').includes(projected)) set.add(svc);
        }
        if (set.size) activeServices = set;
      } catch {}

      const picked = selectIsochroneRepresentativeTrips(station.trains, station.name, activeServices, 96);
      const state = {
        origin: {id: station.id, name: station.name, coord},
        reachMap: new Map(),
        sampled: 0,
        totalCandidates: picked.length,
        complete: picked.length === 0
      };
      currentState = state;
      renderView();

      if (!picked.length) {
        stationReachCache.set(cacheKey, state);
        return;
      }

      // Progressive wave fetch: 10 parallel workers, repaint map every 8 completed trips!
      let cursor = 0;
      let sincePaint = 0;
      async function worker() {
        while (cursor < picked.length && seq === loadSeq && active) {
          const item = picked[cursor++];
          try {
            const trip = await get('/api/trip/' + encodeURIComponent(item.id));
            if (seq !== loadSeq || !active) return;
            mergeTripIntoReachMap(state.reachMap, station.name, trip, dateStr);
          } catch {}
          state.sampled++;
          sincePaint++;
          if (sincePaint >= 8 || state.sampled === picked.length) {
            sincePaint = 0;
            renderView();
          }
        }
      }

      await Promise.all(Array.from({length: Math.min(10, picked.length)}, () => worker()));
      if (seq !== loadSeq || !active) return;
      state.complete = true;
      stationReachCache.set(cacheKey, state);
      renderView();
    }

    function handleMapClick(event) {
      if (!active || typeof map === 'undefined' || !map) return false;
      const hitLayers = ['station-isochrone-dot', 'station-isochrone-label'].filter(id => map.getLayer(id));
      if (!hitLayers.length) return false;
      const hit = map.queryRenderedFeatures(event.point, {layers: hitLayers})
        .find(f => f.properties && f.properties.isOrigin === false);
      if (!hit) return false;

      const p = hit.properties;
      const originName = currentState?.origin?.name || '';
      const box = document.createElement('div');
      box.className = 'iso-popup';
      el('strong', `${originName} → ${p.name}`, box, 'iso-popup-title');
      el('div', `最快 ${p.durationZh} · ${p.trainNumber}（${p.depClock} → ${p.arrClock}）`, box, 'iso-popup-meta');
      const actions = el('div', null, box, 'iso-popup-actions');
      action(actions, `查看 ${p.trainNumber}`, () => {
        close();
        void showTrip(p.tripId);
      }, 'iso-popup-primary');
      if (p.id && typeof stationPair !== 'undefined' && currentState?.origin?.id) {
        action(actions, '对比径路', () => {
          const originId = currentState.origin.id;
          close();
          void stationPair.openByIds(originId, p.id);
        });
      }
      if (p.id) {
        action(actions, `从${p.name}出发`, () => {
          close();
          if (typeof showStation === 'function') {
            void showStation(p.id, false, 'reach');
          }
        });
      }

      if (popup) popup.remove();
      popup = new mapboxgl.Popup({closeButton: true, offset: 10, maxWidth: '340px'})
        .setLngLat(hit.geometry.coordinates)
        .setDOMContent(box)
        .addTo(map);
      return true;
    }

    function close() {
      loadSeq++;
      active = false;
      currentState = null;
      document.body.classList.remove('isochrone-open');
      const panelEl = document.querySelector('#isochrone-panel');
      if (panelEl) panelEl.hidden = true;
      removeLayers();
    }

    function refreshTheme() {
      if (!active || typeof map === 'undefined' || !map) return;
      const dark = document.documentElement.dataset.theme === 'dark';
      if (map.getLayer('station-isochrone-dot')) {
        map.setPaintProperty('station-isochrone-dot', 'circle-stroke-color', dark ? '#0d131a' : '#ffffff');
      }
      if (map.getLayer('station-isochrone-label')) {
        map.setPaintProperty('station-isochrone-label', 'text-color', dark ? '#eef6fb' : '#132924');
        map.setPaintProperty('station-isochrone-label', 'text-halo-color', dark ? 'rgba(13, 19, 26, 0.92)' : 'rgba(255, 255, 255, 0.94)');
      }
    }

    new MutationObserver(refreshTheme).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme']
    });

    return {
      get active() { return active; },
      get maxHours() { return maxHours; },
      get classFilter() { return classFilter; },
      get state() { return currentState; },
      open,
      close,
      handleMapClick
    };
  })();
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    ISOCHRONE_BANDS,
    classifyIsochroneBand,
    formatCompactDuration,
    formatZhDuration,
    isIsochroneFastTrain,
    selectIsochroneRepresentativeTrips,
    mergeTripIntoReachMap,
    buildIsochroneView
  };
}
