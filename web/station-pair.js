'use strict';

// Interactive browser controller for Station-to-Station (A -> B) Direct Train Search &
// Multi-Corridor On-Map Comparison. Relies on pure algorithms in web/station-pair-core.js.

if (typeof document !== 'undefined') {
  window.stationPair = (() => {
    const ROUTE_SOURCE = 'station-pair-routes';
    const ENDPOINT_SOURCE = 'station-pair-endpoints';
    const LAYERS = ['station-pair-label', 'station-pair-pin', 'station-pair-line', 'station-pair-casing'];

    let active = false;
    let loadSeq = 0;
    let state = null;
    let mapCursorBound = false;

    function removeLayers() {
      if (typeof map === 'undefined' || !map) return;
      for (const id of LAYERS) {
        if (map.getLayer(id)) map.removeLayer(id);
      }
      if (map.getSource(ENDPOINT_SOURCE)) map.removeSource(ENDPOINT_SOURCE);
      if (map.getSource(ROUTE_SOURCE)) map.removeSource(ROUTE_SOURCE);
    }

    function bindMapCursor() {
      if (mapCursorBound || typeof map === 'undefined' || !map) return;
      mapCursorBound = true;
      map.on('mousemove', event => {
        if (!active || !map.getLayer('station-pair-line')) return;
        const hits = map.queryRenderedFeatures(event.point, {
          layers: ['station-pair-pin', 'station-pair-line'].filter(id => map.getLayer(id))
        });
        map.getCanvas().style.cursor = hits.length ? 'pointer' : '';
      });
    }

    function ensureLayers() {
      if (typeof map === 'undefined' || !map) return false;
      bindMapCursor();
      const dark = document.documentElement.dataset.theme === 'dark';
      const before = map.getLayer('trip-stop') ? 'trip-stop' : undefined;

      if (!map.getSource(ROUTE_SOURCE)) {
        map.addSource(ROUTE_SOURCE, {type: 'geojson', data: {type: 'FeatureCollection', features: []}});
      }
      if (!map.getLayer('station-pair-casing')) {
        map.addLayer({
          id: 'station-pair-casing',
          type: 'line',
          source: ROUTE_SOURCE,
          layout: {'line-cap': 'round', 'line-join': 'round'},
          paint: {
            'line-color': dark ? '#081018' : '#ffffff',
            'line-width': ['case', ['==', ['get', 'focused'], true], 9, 6],
            'line-opacity': ['case', ['==', ['get', 'dimmed'], true], 0.22, 0.9]
          }
        }, before);
      }
      if (!map.getLayer('station-pair-line')) {
        map.addLayer({
          id: 'station-pair-line',
          type: 'line',
          source: ROUTE_SOURCE,
          layout: {'line-cap': 'round', 'line-join': 'round'},
          paint: {
            'line-color': ['get', 'color'],
            'line-width': ['case', ['==', ['get', 'focused'], true], 5.5, 3.5],
            'line-opacity': ['case', ['==', ['get', 'dimmed'], true], 0.28, 0.95]
          }
        }, before);
      }

      if (!map.getSource(ENDPOINT_SOURCE)) {
        map.addSource(ENDPOINT_SOURCE, {type: 'geojson', data: {type: 'FeatureCollection', features: []}});
      }
      if (!map.getLayer('station-pair-pin')) {
        map.addLayer({
          id: 'station-pair-pin',
          type: 'circle',
          source: ENDPOINT_SOURCE,
          paint: {
            'circle-radius': 8,
            'circle-color': ['case', ['==', ['get', 'role'], 'origin'], '#10b981', '#e11d48'],
            'circle-stroke-width': 2.5,
            'circle-stroke-color': dark ? '#0d131a' : '#ffffff'
          }
        });
      }
      if (!map.getLayer('station-pair-label')) {
        map.addLayer({
          id: 'station-pair-label',
          type: 'symbol',
          source: ENDPOINT_SOURCE,
          layout: {
            'text-field': ['get', 'label'],
            'text-font': ['Open Sans Bold'],
            'text-size': 13,
            'text-offset': [0, 1.35],
            'text-anchor': 'top',
            'text-allow-overlap': true,
            'text-ignore-placement': true
          },
          paint: {
            'text-color': dark ? '#f0f7fb' : '#132924',
            'text-halo-color': dark ? 'rgba(13, 19, 26, 0.94)' : 'rgba(255, 255, 255, 0.96)',
            'text-halo-width': 2
          }
        });
      }
      return true;
    }

    function stationMapCoord(station) {
      if (Array.isArray(station?.mapPosition) && station.mapPosition.length >= 2) return station.mapPosition;
      if (Number.isFinite(station?.lon) && Number.isFinite(station?.lat)) {
        return typeof toMapCoordinates === 'function' ? toMapCoordinates([station.lon, station.lat]) : [station.lon, station.lat];
      }
      return null;
    }

    function updateMapOverlay(fitToRoutes = false) {
      if (!active || !state || !ensureLayers()) return;
      const focusId = state.hoveredCorridor || state.selectedCorridor || null;
      const ordered = [...state.corridors].sort((a, b) =>
        Number(a.id === focusId) - Number(b.id === focusId)
      );

      const routeFeatures = ordered
        .filter(c => Array.isArray(c.mapCoords) && c.mapCoords.length >= 2)
        .map(c => ({
          type: 'Feature',
          properties: {
            id: c.id,
            label: c.label,
            color: c.color,
            focused: focusId === c.id,
            dimmed: Boolean(focusId && focusId !== c.id)
          },
          geometry: {type: 'LineString', coordinates: c.mapCoords}
        }));

      const ptA = stationMapCoord(state.from);
      const ptB = stationMapCoord(state.to);
      const endpointFeatures = [];
      if (ptA) {
        endpointFeatures.push({
          type: 'Feature',
          properties: {role: 'origin', stationId: state.from.id, label: `始 · ${state.from.name}`},
          geometry: {type: 'Point', coordinates: ptA}
        });
      }
      if (ptB) {
        endpointFeatures.push({
          type: 'Feature',
          properties: {role: 'dest', stationId: state.to.id, label: `终 · ${state.to.name}`},
          geometry: {type: 'Point', coordinates: ptB}
        });
      }

      map.getSource(ROUTE_SOURCE)?.setData({type: 'FeatureCollection', features: routeFeatures});
      map.getSource(ENDPOINT_SOURCE)?.setData({type: 'FeatureCollection', features: endpointFeatures});

      if (fitToRoutes && typeof map.fitBounds === 'function') {
        const pts = [];
        for (const f of routeFeatures) {
          const coords = f.geometry.coordinates;
          const step = Math.max(1, Math.floor(coords.length / 40));
          for (let i = 0; i < coords.length; i += step) pts.push(coords[i]);
          pts.push(coords[coords.length - 1]);
        }
        if (ptA) pts.push(ptA);
        if (ptB) pts.push(ptB);
        if (pts.length >= 2) {
          let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
          for (const [x, y] of pts) {
            if (x < minX) minX = x;
            if (x > maxX) maxX = x;
            if (y < minY) minY = y;
            if (y > maxY) maxY = y;
          }
          const isMobile = window.innerWidth <= 680;
          map.fitBounds([[minX, minY], [maxX, maxY]], {
            padding: isMobile
              ? {top: 64, right: 56, bottom: 270, left: 56}
              : {top: 72, right: 64, bottom: 90, left: 410},
            maxZoom: 11.5,
            duration: 500
          });
        }
      }
    }

    function handleMapClick(event) {
      if (!active || !state || typeof map === 'undefined' || !map) return false;
      const pinLayers = ['station-pair-pin', 'station-pair-label'].filter(id => map.getLayer(id));
      if (pinLayers.length) {
        const pin = map.queryRenderedFeatures(event.point, {layers: pinLayers})[0];
        if (pin?.properties?.stationId) {
          void showStation(pin.properties.stationId);
          return true;
        }
      }
      const lineLayers = ['station-pair-line', 'station-pair-casing'].filter(id => map.getLayer(id));
      if (lineLayers.length) {
        const hit = map.queryRenderedFeatures(event.point, {layers: lineLayers})[0];
        if (hit?.properties?.id) {
          const cid = hit.properties.id;
          state.selectedCorridor = state.selectedCorridor === cid ? null : cid;
          state.hoveredCorridor = null;
          updateMapOverlay(false);
          renderPanel();
          return true;
        }
      }
      return false;
    }

    function refreshTheme() {
      if (!active || typeof map === 'undefined' || !map) return;
      const dark = document.documentElement.dataset.theme === 'dark';
      if (map.getLayer('station-pair-casing')) {
        map.setPaintProperty('station-pair-casing', 'line-color', dark ? '#081018' : '#ffffff');
      }
      if (map.getLayer('station-pair-pin')) {
        map.setPaintProperty('station-pair-pin', 'circle-stroke-color', dark ? '#0d131a' : '#ffffff');
      }
      if (map.getLayer('station-pair-label')) {
        map.setPaintProperty('station-pair-label', 'text-color', dark ? '#f0f7fb' : '#132924');
        map.setPaintProperty('station-pair-label', 'text-halo-color', dark ? 'rgba(13, 19, 26, 0.94)' : 'rgba(255, 255, 255, 0.96)');
      }
    }

    new MutationObserver(refreshTheme).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme']
    });

    function clear() {
      loadSeq++;
      active = false;
      state = null;
      removeLayers();
      if (typeof map !== 'undefined' && map?.getCanvas) {
        map.getCanvas().style.cursor = '';
      }
    }

    function activeTimelineDate() {
      if (typeof liveTimeline !== 'undefined' && typeof liveTimeline.iso === 'function') {
        return liveTimeline.iso(liveTimeline.time()).slice(0, 10);
      }
      return new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
    }

    async function resolveStationToken(rawToken) {
      const clean = normalizeStationToken(rawToken);
      if (!clean) return null;
      const stripped = clean.length > 2 && clean.endsWith('站') ? clean.slice(0, -1) : clean;
      const hits = await get('/api/search?' + new URLSearchParams({q: stripped, scope: 'station'}));
      const list = (hits?.stations || []).filter(s => !s.sourceOnly);
      if (!list.length) return null;
      const upper = stripped.toUpperCase();
      const exact = list.find(s => s.name === clean || s.name === stripped || s.id.toUpperCase() === upper);
      return {station: exact || list[0], exact: Boolean(exact), candidates: list};
    }

    function filteredAndSortedTrains() {
      if (!state) return [];
      let rows = state.trains;
      if (state.classFilter === 'fast') rows = rows.filter(t => t.fast);
      else if (state.classFilter === 'conv') rows = rows.filter(t => !t.fast);
      if (state.selectedCorridor) {
        rows = rows.filter(t => t.corridorId === state.selectedCorridor);
      }
      const out = [...rows];
      if (state.sortBy === 'duration') {
        out.sort((a, b) => a.durationSec - b.durationSec || a.depSecOfDay - b.depSecOfDay);
      } else {
        out.sort((a, b) => a.depSecOfDay - b.depSecOfDay || a.durationSec - b.durationSec);
      }
      return out;
    }

    function corridorById(id) {
      return state?.corridors.find(c => c.id === id) || null;
    }

    function renderPanel() {
      if (!active || !state || typeof panel === 'undefined') return;
      const titleText = `${state.from.name} → ${state.to.name}`;
      syncShareState(
        {from: state.from.name, to: state.to.name, date: state.dateStr},
        `${titleText} 直达车次与径路对比${pageBrandSuffix}`
      );
      section(titleText, true);

      const toolbar = el('div', null, panel, 'pair-toolbar');
      const swapBtn = action(toolbar, '⇄ 反向', () => {
        void openByStations(state.to, state.from, {dateStr: state.dateStr, focusView: true});
      }, 'pair-swap-btn');
      swapBtn.id = 'pair-swap-btn';
      swapBtn.title = `切换为 ${state.to.name} → ${state.from.name}`;

      if (typeof stationPairPicker !== 'undefined') {
        const editBtn = action(toolbar, state.editorOpen ? '收起' : '改起止', () => {
          state.editorOpen = !state.editorOpen;
          if (!state.editorOpen) stationPairPicker.cancelPicking(false);
          renderPanel();
        }, 'pair-edit-btn');
        editBtn.id = 'pair-edit-btn';
        editBtn.setAttribute('aria-expanded', String(Boolean(state.editorOpen)));
        editBtn.title = '原地修改出发站或到达站（支持联想与地图点选）';
      }

      const dateInput = document.createElement('input');
      dateInput.type = 'date';
      dateInput.id = 'pair-date-input';
      dateInput.className = 'pair-date-input';
      dateInput.value = state.dateStr;
      dateInput.setAttribute('aria-label', '查询日期');
      dateInput.onchange = () => {
        if (/^\d{4}-\d{2}-\d{2}$/.test(dateInput.value) && dateInput.value !== state.dateStr) {
          void openByStations(state.from, state.to, {dateStr: dateInput.value, focusView: false});
        }
      };
      toolbar.append(dateInput);

      const stationLinks = el('div', null, toolbar, 'pair-station-links');
      action(stationLinks, state.from.name, () => showStation(state.from.id), 'pair-link-btn');
      action(stationLinks, state.to.name, () => showStation(state.to.id), 'pair-link-btn');

      if (state.editorOpen && typeof stationPairPicker !== 'undefined') {
        const editorWrap = el('div', null, panel, 'pair-result-editor');
        const picker = stationPairPicker.createDualPicker({
          idPrefix: 'result-pair',
          initialFrom: state.from,
          initialTo: state.to,
          dateStr: state.dateStr,
          submitLabel: '重新对比'
        });
        editorWrap.append(picker.el);
      }

      const summary = el('div', null, panel, 'pair-summary');
      if (!state.trains.length) {
        const msg = state.allCount > 0
          ? `${state.dateStr} 当日无直达班次（快照其他日期共 ${state.allCount} 趟）。`
          : `快照中暂无 ${state.from.name} → ${state.to.name} 的直达列车。`;
        el('p', msg, summary, 'pair-empty-msg');
        if (state.siblingSuggestions?.length) {
          const sug = el('div', null, panel, 'pair-siblings');
          el('span', '同城站对试试：', sug, 'pair-siblings-label');
          for (const pair of state.siblingSuggestions) {
            action(sug, `${pair.fromName} → ${pair.toName}`, () => {
              void openByIds(pair.fromId, pair.toId, {dateStr: state.dateStr, focusView: true});
            }, 'pair-sibling-chip');
          }
        }
        return;
      }

      const fastest = [...state.trains].sort((a, b) => a.durationSec - b.durationSec)[0];
      const fastTotal = state.trains.filter(t => t.fast).length;
      const convTotal = state.trains.length - fastTotal;
      const routeStatus = state.scanning
        ? `解析径路 ${state.scanned}/${state.scanTotal}…`
        : state.corridors.length > 1
          ? `${state.corridors.length} 条径路可对比`
          : state.corridors.length === 1
            ? `1 条径路 · ${state.corridors[0].distanceKm} km`
            : '径路待解析';
      el('strong', `直达 ${state.trains.length} 趟`, summary);
      el('span', `最快 ${formatPairDuration(fastest.durationSec)}（${fastest.number}）· ${routeStatus}`, summary, 'pair-summary-sub');
      if (state.extended) {
        el('div', '当前日期超出快照截止日，按末期 28 天图定周期推演。', summary, 'pair-cycle-note');
      }

      if (state.corridors.length > 0) {
        const corSection = el('div', null, panel, 'pair-corridors');
        const corHead = el('div', null, corSection, 'pair-corridors-head');
        el('span', state.corridors.length > 1 ? '多径路对比（点选筛选 · 悬停高亮）' : '运行径路', corHead, 'pair-corridors-title');
        if (state.selectedCorridor) {
          action(corHead, '显示全部', () => {
            state.selectedCorridor = null;
            state.hoveredCorridor = null;
            updateMapOverlay(false);
            renderPanel();
          }, 'pair-clear-corridor');
        }
        const collapsedLimit = 4;
        const visibleCorridors = state.corridorsExpanded || state.corridors.length <= collapsedLimit
          ? state.corridors
          : state.corridors.slice(0, collapsedLimit);
        for (const c of visibleCorridors) {
          const matchedCount = state.trains.filter(t => t.corridorId === c.id).length;
          const card = document.createElement('button');
          card.type = 'button';
          card.className = 'pair-corridor-card';
          card.dataset.corridorId = c.id;
          card.setAttribute('aria-pressed', String(state.selectedCorridor === c.id));
          card.style.setProperty('--corridor-color', c.color);

          const top = el('div', null, card, 'pair-cor-top');
          el('i', '', top, 'pair-cor-swatch');
          el('strong', c.label, top, 'pair-cor-label');
          el('span', `${c.distanceKm} km`, top, 'pair-cor-km');

          const meta = el('div', null, card, 'pair-cor-meta');
          const durText = c.minDurationSec && c.maxDurationSec && c.maxDurationSec - c.minDurationSec >= 300
            ? `${formatPairDuration(c.minDurationSec)} ~ ${formatPairDuration(c.maxDurationSec)}`
            : formatPairDuration(c.minDurationSec);
          const countText = matchedCount > 0 ? `${matchedCount} 趟` : `已采样 ${c.sampledCount} 趟`;
          el('span', `${countText} · 用时 ${durText}`, meta);

          card.onclick = () => {
            state.selectedCorridor = state.selectedCorridor === c.id ? null : c.id;
            updateMapOverlay(false);
            renderPanel();
          };
          card.onmouseenter = () => {
            state.hoveredCorridor = c.id;
            updateMapOverlay(false);
          };
          card.onmouseleave = () => {
            if (state.hoveredCorridor === c.id) {
              state.hoveredCorridor = null;
              updateMapOverlay(false);
            }
          };
          corSection.append(card);
        }
        if (state.corridors.length > collapsedLimit) {
          action(
            corSection,
            state.corridorsExpanded ? '收起多余径路' : `展开全部 ${state.corridors.length} 条径路`,
            () => {
              state.corridorsExpanded = !state.corridorsExpanded;
              renderPanel();
            },
            'pair-corridors-toggle'
          );
        }
      }

      const controls = el('div', null, panel, 'pair-controls');
      const filterGroup = el('div', null, controls, 'pair-filter-group');
      filterGroup.setAttribute('role', 'group');
      filterGroup.setAttribute('aria-label', '车种筛选');
      for (const [id, label] of [
        ['all', `全部 ${state.trains.length}`],
        ['fast', `动车 ${fastTotal}`],
        ['conv', `普速 ${convTotal}`]
      ]) {
        const b = action(filterGroup, label, () => {
          state.classFilter = id;
          renderPanel();
        }, 'pair-chip');
        b.setAttribute('aria-pressed', String(state.classFilter === id));
      }

      const sortGroup = el('div', null, controls, 'pair-sort-group');
      sortGroup.setAttribute('role', 'group');
      sortGroup.setAttribute('aria-label', '排序方式');
      for (const [id, label] of [['dep', '发车'], ['duration', '耗时']]) {
        const b = action(sortGroup, label, () => {
          state.sortBy = id;
          renderPanel();
        }, 'pair-chip');
        b.setAttribute('aria-pressed', String(state.sortBy === id));
      }

      const visible = filteredAndSortedTrains();
      const list = el('div', null, panel, 'pair-list');
      if (!visible.length) {
        el('p', '当前筛选条件下没有车次。', list, 'meta');
        return;
      }

      for (const tr of visible) {
        const cor = corridorById(tr.corridorId);
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'pair-row';
        row.dataset.tripId = tr.id;
        const ink = (typeof trainClasses !== 'undefined' && trainClasses[tr.number[0]]?.[1]) || '#236553';

        const left = el('div', null, row, 'pair-row-left');
        const badge = el('span', tr.number, left, 'pair-badge');
        badge.style.setProperty('--pair-ink', ink);
        if (cor) {
          const dot = el('i', '', left, 'pair-row-cor-dot');
          dot.style.background = cor.color;
          dot.title = `${cor.label} · ${cor.distanceKm} km`;
        }

        const mid = el('div', null, row, 'pair-row-mid');
        const clockLine = el('div', null, mid, 'pair-row-times');
        el('strong', tr.depClock, clockLine);
        el('span', '→', clockLine, 'pair-row-arrow');
        el('strong', tr.arrClock, clockLine);
        if (tr.dayDelta > 0) el('sup', `+${tr.dayDelta}`, clockLine, 'pair-day-delta');
        const subParts = [];
        if (tr.origin && tr.destination) subParts.push(`${tr.origin}→${tr.destination}`);
        if (tr.intermediateCount !== null) subParts.push(tr.intermediateCount === 0 ? '直达' : `经停${tr.intermediateCount}站`);
        else subParts.push(tr.stopSpan <= 1 ? '直达' : `经停${tr.stopSpan - 1}站`);
        el('div', subParts.join(' · '), mid, 'pair-row-sub');

        const right = el('div', null, row, 'pair-row-right');
        el('strong', formatPairDuration(tr.durationSec), right, 'pair-row-dur');
        if (tr.distanceKm) el('small', `${Math.round(tr.distanceKm)} km`, right, 'pair-row-km');

        row.onclick = () => {
          void showTrip(tr.id, tr.originServiceDate || state.dateStr);
        };
        row.onmouseenter = () => {
          if (tr.corridorId) {
            state.hoveredCorridor = tr.corridorId;
            updateMapOverlay(false);
          }
        };
        row.onmouseleave = () => {
          if (state.hoveredCorridor && tr.corridorId === state.hoveredCorridor) {
            state.hoveredCorridor = null;
            updateMapOverlay(false);
          }
        };
        list.append(row);
      }
    }

    async function discoverCorridors(seq, focusView) {
      if (!active || !state || seq !== loadSeq || !state.trains.length) return;
      const reps = selectRepresentativePairTrips(state.trains, 36);
      state.scanning = true;
      state.scanned = 0;
      state.scanTotal = reps.length;
      renderPanel();

      const legs = [];
      const batchSize = 12;
      let fitted = false;

      const recompute = (shouldFit) => {
        if (!active || !state || seq !== loadSeq) return;
        const corridors = clusterCorridors(legs, 12, 0.18);
        state.corridors = corridors;

        const corByTrip = new Map();
        const bucketCor = new Map();
        for (const c of corridors) {
          for (const tid of c.tripIds) corByTrip.set(tid, c);
        }
        const legByTrip = new Map(legs.map(l => [l.tripId, l]));
        for (const leg of legs) {
          const c = corByTrip.get(leg.tripId);
          if (!c || !leg.train) continue;
          const bKey = `${leg.train.fast ? 1 : 0}|${leg.train.origin}|${leg.train.destination}`;
          if (!bucketCor.has(bKey)) bucketCor.set(bKey, new Set());
          bucketCor.get(bKey).add(c.id);
        }

        for (const tr of state.trains) {
          const leg = legByTrip.get(tr.id);
          if (leg) {
            tr.distanceKm = leg.distanceKm;
            tr.intermediateCount = leg.intermediateStops.length;
          }
          const directCor = corByTrip.get(tr.id);
          if (directCor) {
            tr.corridorId = directCor.id;
          } else if (corridors.length === 1) {
            tr.corridorId = corridors[0].id;
            if (!tr.distanceKm) tr.distanceKm = corridors[0].distanceKm;
          } else if (corridors.length > 1) {
            const bKey = `${tr.fast ? 1 : 0}|${tr.origin}|${tr.destination}`;
            const bSet = bucketCor.get(bKey);
            if (bSet && bSet.size === 1) {
              tr.corridorId = [...bSet][0];
              continue;
            }
            let best = null;
            let bestScore = Infinity;
            for (const c of corridors) {
              const sameTier = tr.fast ? c.fastCount > 0 : c.convCount > 0;
              const lo = c.minDurationSec ?? tr.durationSec;
              const hi = c.maxDurationSec ?? tr.durationSec;
              const distToRange = tr.durationSec < lo ? lo - tr.durationSec : tr.durationSec > hi ? tr.durationSec - hi : 0;
              const score = (sameTier ? 0 : 1e6) + distToRange * 10 - Math.min(c.sampledCount, 50);
              if (score < bestScore) {
                bestScore = score;
                best = c;
              }
            }
            if (best) tr.corridorId = best.id;
          }
        }
        updateMapOverlay(shouldFit);
        renderPanel();
      };

      for (let i = 0; i < reps.length; i += batchSize) {
        if (!active || !state || seq !== loadSeq) return;
        const batch = reps.slice(i, i + batchSize);
        const fetched = await Promise.all(batch.map(async tr => {
          try {
            const key = encodeURIComponent(tr.id);
            const trip = await get('/api/trip/' + key);
            if (tripNeedsDisplayLegs(trip, state.from.name, state.to.name, state.from.id, state.to.id, tr.seqA, tr.seqB)) {
              const displayLegs = await get('/api/region-live?trip=' + key).catch(() => []);
              return {tr, trip: {...trip, displayLegs}};
            }
            return {tr, trip};
          } catch {
            return null;
          }
        }));
        if (!active || !state || seq !== loadSeq) return;
        for (const item of fetched) {
          state.scanned++;
          if (!item?.trip) continue;
          const sliced = sliceTripLegGeometry(
            item.trip, state.from.name, state.to.name, state.from.id, state.to.id, null, item.tr.seqA, item.tr.seqB
          );
          if (sliced && sliced.coords.length >= 2) {
            legs.push({tripId: item.tr.id, train: item.tr, ...sliced});
          }
        }
        if (legs.length && (!fitted || i + batchSize >= reps.length)) {
          recompute(Boolean(focusView && !fitted));
          fitted = true;
        }
      }

      if (!active || !state || seq !== loadSeq) return;
      state.scanning = false;
      recompute(Boolean(focusView && !fitted));
    }

    async function computeSiblingSuggestions(fromStation, toStation) {
      const stripSuffix = name => name.replace(/(?:东|西|南|北|虹桥|站)$/, '');
      const prefixA = stripSuffix(fromStation.name);
      const prefixB = stripSuffix(toStation.name);
      if (prefixA.length < 2 || prefixB.length < 2) return [];
      try {
        const [hitsA, hitsB] = await Promise.all([
          get('/api/search?' + new URLSearchParams({q: prefixA, scope: 'station'})),
          get('/api/search?' + new URLSearchParams({q: prefixB, scope: 'station'}))
        ]);
        const candsA = (hitsA?.stations || []).filter(s => !s.sourceOnly && s.name.startsWith(prefixA)).slice(0, 3);
        const candsB = (hitsB?.stations || []).filter(s => !s.sourceOnly && s.name.startsWith(prefixB)).slice(0, 3);
        const out = [];
        for (const a of candsA) {
          for (const b of candsB) {
            if (a.id === fromStation.id && b.id === toStation.id) continue;
            if (a.id === b.id) continue;
            out.push({fromId: a.id, fromName: a.name, toId: b.id, toName: b.name});
            if (out.length >= 4) return out;
          }
        }
        return out;
      } catch {
        return [];
      }
    }

    async function openByStations(stationA, stationB, opts = {}) {
      if (!stationA || !stationB || stationA.id === stationB.id) return false;
      if (typeof theaterMode !== 'undefined' && theaterMode.active) theaterMode.setActive(false);
      clearMapSelection(false);
      if (typeof panelVersion !== 'undefined') ++panelVersion;
      const seq = ++loadSeq;
      const dateStr = opts.dateStr && /^\d{4}-\d{2}-\d{2}$/.test(opts.dateStr)
        ? opts.dateStr
        : activeTimelineDate();
      const focusView = opts.focusView !== false;

      setPanelWindow('info');
      panel.replaceChildren(loadingIndicator());
      panel.scrollTop = 0;

      try {
        const calA = await get('/api/station-calendar/' + encodeURIComponent(stationA.id)).catch(() => null);
        if (seq !== loadSeq) return false;
        const horizon = typeof spaceTime !== 'undefined' ? spaceTime.horizon() : null;
        const intersected = intersectDirectStationTrains(stationA, stationB, calA, dateStr, horizon);
        const siblingSuggestions = intersected.trains.length === 0
          ? await computeSiblingSuggestions(stationA, stationB)
          : [];
        if (seq !== loadSeq) return false;

        active = true;
        state = {
          from: stationA,
          to: stationB,
          dateStr,
          trains: intersected.trains,
          allCount: intersected.allCount,
          extended: intersected.extended,
          corridors: [],
          corridorsExpanded: false,
          editorOpen: false,
          classFilter: 'all',
          sortBy: 'dep',
          selectedCorridor: null,
          hoveredCorridor: null,
          scanning: intersected.trains.length > 0,
          scanned: 0,
          scanTotal: Math.min(intersected.trains.length, 36),
          siblingSuggestions
        };
        renderPanel();
        updateMapOverlay(focusView && !intersected.trains.length);
        if (intersected.trains.length) {
          void discoverCorridors(seq, focusView);
        }
        return true;
      } catch (err) {
        if (seq === loadSeq) {
          panel.replaceChildren(el('p', `站到站查询失败（${err.message}）`));
        }
        return false;
      }
    }

    async function openByIds(idA, idB, opts = {}) {
      if (!idA || !idB || idA === idB) return false;
      if (typeof theaterMode !== 'undefined' && theaterMode.active) theaterMode.setActive(false);
      clearMapSelection(false);
      if (typeof panelVersion !== 'undefined') ++panelVersion;
      const seq = ++loadSeq;
      setPanelWindow('info');
      panel.replaceChildren(loadingIndicator());
      try {
        const [stationA, stationB] = await Promise.all([
          get('/api/station/' + encodeURIComponent(idA)),
          get('/api/station/' + encodeURIComponent(idB))
        ]);
        if (seq !== loadSeq) return false;
        return openByStations(stationA, stationB, opts);
      } catch (err) {
        if (seq === loadSeq) {
          panel.replaceChildren(el('p', `站到站读取失败（${err.message}）`));
        }
        return false;
      }
    }

    async function openByNames(fromRaw, toRaw, opts = {}) {
      const startPanelVersion = typeof panelVersion !== 'undefined' ? panelVersion : null;
      const [resA, resB] = await Promise.all([
        resolveStationToken(fromRaw),
        resolveStationToken(toRaw)
      ]);
      if (startPanelVersion !== null && panelVersion !== startPanelVersion) return true;
      if (!resA || !resB) {
        if (opts.arrow) {
          clearMapSelection();
          setPanelWindow('search');
          section('站到站查询');
          const missing = [!resA ? fromRaw : '', !resB ? toRaw : ''].filter(Boolean).join('、');
          el('p', `未找到带时刻表的车站「${missing}」，请检查站名后重试。`, panel);
          return true;
        }
        return false;
      }
      if (resA.station.id === resB.station.id) {
        if (opts.arrow) {
          clearMapSelection();
          setPanelWindow('search');
          section('站到站查询');
          el('p', `出发站与到达站相同（${resA.station.name}），请输入两个不同车站。`, panel);
          return true;
        }
        return false;
      }
      if (!opts.explicit && (!resA.exact || !resB.exact)) {
        return false;
      }
      return openByIds(resA.station.id, resB.station.id, opts);
    }

    // Compact inline destination picker rendered inside a Station Card when user clicks "站到站查询".
    function createInlinePicker(fromStation) {
      const wrap = document.createElement('div');
      wrap.className = 'pair-inline-picker';
      wrap.hidden = true;

      const formRow = document.createElement('form');
      formRow.className = 'pair-inline-form';
      const input = document.createElement('input');
      input.type = 'search';
      input.id = 'station-pair-dest-input';
      input.className = 'pair-inline-input';
      input.placeholder = `从${fromStation.name}出发，输入到达站…`;
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.setAttribute('aria-label', `从${fromStation.name}出发的到达站`);
      const goBtn = document.createElement('button');
      goBtn.type = 'submit';
      goBtn.className = 'pair-inline-go';
      goBtn.textContent = '对比';
      formRow.append(input, goBtn);

      const suggestBox = document.createElement('div');
      suggestBox.className = 'pair-inline-suggest';
      suggestBox.hidden = true;
      wrap.append(formRow, suggestBox);

      let timer = null;
      let reqId = 0;
      let lastMatches = [];

      const renderSuggest = (stations) => {
        lastMatches = stations;
        suggestBox.replaceChildren();
        if (!stations.length) {
          suggestBox.hidden = true;
          return;
        }
        for (const st of stations) {
          const item = action(suggestBox, st.name, () => {
            void openByIds(fromStation.id, st.id);
          }, 'pair-inline-option');
          if (st.id) el('small', st.id, item);
        }
        suggestBox.hidden = false;
      };

      input.oninput = () => {
        clearTimeout(timer);
        const raw = input.value.trim();
        if (!raw) {
          renderSuggest([]);
          return;
        }
        const myReq = ++reqId;
        timer = setTimeout(async () => {
          try {
            const stripped = raw.length > 2 && raw.endsWith('站') ? raw.slice(0, -1) : raw;
            const hits = await get('/api/search?' + new URLSearchParams({q: stripped, scope: 'station'}));
            if (myReq !== reqId) return;
            const list = (hits?.stations || [])
              .filter(s => !s.sourceOnly && s.id !== fromStation.id)
              .slice(0, 6);
            renderSuggest(list);
          } catch {
            if (myReq === reqId) renderSuggest([]);
          }
        }, 120);
      };

      formRow.onsubmit = async (ev) => {
        ev.preventDefault();
        const raw = input.value.trim();
        if (!raw) return;
        const stripped = raw.length > 2 && raw.endsWith('站') ? raw.slice(0, -1) : raw;
        const exact = lastMatches.find(s => s.name === raw || s.name === stripped || s.id.toUpperCase() === stripped.toUpperCase());
        if (exact) {
          void openByIds(fromStation.id, exact.id);
          return;
        }
        if (lastMatches.length === 1) {
          void openByIds(fromStation.id, lastMatches[0].id);
          return;
        }
        await openByNames(fromStation.name, raw, {explicit: true, arrow: true});
      };

      return {wrap, input};
    }

    return {
      get active() { return active; },
      get state() { return state; },
      parseQuery: parseStationPairQuery,
      openByStations,
      openByIds,
      openByNames,
      createInlinePicker,
      handleMapClick,
      clear
    };
  })();
}
