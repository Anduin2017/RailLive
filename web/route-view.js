'use strict';

// Trip & railway-line detail panels, selected-route GeoJSON overlays, and stop badges.
// Loaded before app.js (mirroring station-view.js) to keep app.js focused on shell & map lifecycle.

let route = {type: 'FeatureCollection', features: []};
const railOrange = '#bf510b';
const selectionColor = ['case', ['has', 'railway'], railOrange, '#7643b5'];

function refreshRoute() {
  const source = map && map.getSource('selected-route');
  if (source) source.setData(route);
}

function hasPosition(stop) {
  return Number.isFinite(stop.lon) && Number.isFinite(stop.lat) && (!stop.coordinateQuality || stop.coordinateQuality === 'reference');
}

function safeExternalUrl(raw) {
  if (typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  if (!trimmed) return '';
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.href : '';
  } catch {
    return '';
  }
}

function polylineLengthMeters(pts) {
  let total = 0;
  for (let i = 1; i < pts.length; i++) {
    const dx = (pts[i][0] - pts[i - 1][0]) * Math.cos((pts[i][1] + pts[i - 1][1]) * Math.PI / 360) * 111320;
    const dy = (pts[i][1] - pts[i - 1][1]) * 111320;
    total += Math.hypot(dx, dy);
  }
  return total;
}

// Render color-coded routing diagnostics (?debug=routing) and summarize OSM coverage per trip.
function buildRoutingDebugRoute(trip, addLine) {
  let totalM = 0, osmM = 0, singleM = 0, fallbackM = 0, fallbackSpans = 0;
  const spanState = flags => !(flags & 2) ? 'fallback' : (flags & 1) ? 'double' : 'single';
  const recordLen = (lenM, state) => {
    totalM += lenM;
    if (state === 'fallback') { fallbackM += lenM; fallbackSpans += 1; }
    else { osmM += lenM; if (state === 'single') singleM += lenM; }
  };

  const rawGeom = trip.geometry || [];
  const spans = trip.trackSpans || [];
  if (rawGeom.length >= 2 && spans.length) {
    for (const sp of spans) {
      const i0 = Math.max(0, sp[0]), i1 = Math.min(rawGeom.length - 1, sp[1]);
      if (i1 <= i0) continue;
      const slice = rawGeom.slice(i0, i1 + 1);
      const state = spanState(sp[4] || 0);
      const lenM = Math.max(0, (sp[3] ?? 0) - (sp[2] ?? 0)) || polylineLengthMeters(slice);
      recordLen(lenM, state);
      addLine(slice.map(toMapCoordinates), state === 'fallback', state);
    }
  } else if (rawGeom.length >= 2) {
    const state = trip.osmRouted ? (trip.directedTrack ? 'double' : 'single') : 'fallback';
    recordLen(polylineLengthMeters(rawGeom), state);
    addLine(rawGeom.map(toMapCoordinates), state === 'fallback', state);
  }
  for (const leg of trip.displayLegs || []) {
    if (!leg.path || leg.path.length < 2) continue;
    const state = leg.osmRouted ? (leg.directedTrack ? 'double' : 'single') : 'fallback';
    const lenM = Math.max(0, leg.path.at(-1)[0] - leg.path[0][0]);
    recordLen(lenM, state);
    addLine(leg.path.map(([, x, y]) => toMapCoordinates([x, y])), true, state);
  }
  if (totalM > 0) {
    debugTripStats = {
      label: formatTrainNumbers(trip),
      totalKm: totalM / 1000,
      osmPct: (100 * osmM) / totalM,
      singleKm: singleM / 1000,
      fallbackKm: fallbackM / 1000,
      fallbackSpans
    };
    trip._debugSummary = debugTripStats;
  }
  renderRoutingDebugBanner();
}

function setRoute(trip, focusView = followView.trip) {
  const stops = trip.stops.map((stop, index) => ({...stop, number: index + 1,
    position: trip.matchedPath?.stops[index].at != null
      ? toMapCoordinates(trip.matchedPath.path.point(trip.matchedPath.stops[index].at))
      : stop.mapPosition || (hasPosition(stop) && toMapCoordinates([stop.lon, stop.lat]))})).filter(stop => stop.position);
  route = {type: 'FeatureCollection', features: []};
  function addLine(coordinates, estimated, debugState = null) {
    if (coordinates.length >= 2) {
      const properties = debugState ? {estimated, debugState} : {estimated};
      route.features.push({type: 'Feature', properties, geometry: {type: 'LineString', coordinates}});
    }
  }
  debugTripStats = null;
  if (routingDebug) {
    buildRoutingDebugRoute(trip, addLine);
  } else if (trip.displayLegs?.length || trip.inferredLegs) {
    const overrides = new Map((trip.displayLegs || []).map(leg => [leg.seq, leg]));
    for (let seq = 0; seq < trip.stops.length - 1; seq++) {
      const leg = overrides.get(seq);
      if (leg) {
        addLine(leg.path.map(([, x, y]) => toMapCoordinates([x, y])), true);
      } else if (trip.inferredLegs) {
        const span = trip.inferredLegs[seq];
        if (span) {
          const matched = trip.matchedPath?.stops;
          const a = matched?.[seq]?.at, b = matched?.[seq + 1]?.at;
          if (trip.matchedPath?.path?.betweenPieces && a != null && b != null && b > a) {
            for (const coords of trip.matchedPath.path.betweenPieces(a, b)) addLine(coords.map(toMapCoordinates), true);
          } else {
            addLine(trip.geometry.slice(span[0], span[1] + 1).map(toMapCoordinates), true);
          }
        }
      } else if (trip.matchedPath) {
        const {path, stops: matched} = trip.matchedPath;
        const a = matched[seq].at, b = matched[seq + 1].at;
        if (a !== null && b !== null && b > a) {
          for (const coords of path.betweenPieces(a, b)) addLine(coords.map(toMapCoordinates), false);
        }
      }
    }
  } else if (trip.matchedPath?.stops[0].at != null && trip.matchedPath.stops.at(-1).at != null) {
    const {path, stops: matched} = trip.matchedPath;
    for (const coords of path.betweenPieces(matched[0].at, matched.at(-1).at)) addLine(coords.map(toMapCoordinates), false);
  } else if (trip.matchedPath?.path?.pieces?.length) {
    for (const piece of trip.matchedPath.path.pieces) addLine(piece.map(([, x, y]) => toMapCoordinates([x, y])), false);
  } else {
    addLine(trip.geometry ? trip.geometry.map(toMapCoordinates) : stops.map(s => s.position), !trip.geometry);
  }
  const line = route.features.flatMap(f => f.geometry.coordinates);
  for (const stop of stops) {
    route.features.push({type: 'Feature', properties: {name: stop.name, id: stop.id, number: stop.number},
      geometry: {type: 'Point', coordinates: stop.position}});
  }
  refreshRoute();
  if (map && (trip.liveLine === 'catalog' || focusView) && trip.liveLine !== 'region' && line.length) {
    const bounds = line.concat(stops.map(stop => stop.position)).reduce((box, point) => box.extend(point), new mapboxgl.LngLatBounds());
    fit(bounds);
  }
}

function showTime(value) {
  if (!value) return '—';
  const [hour, minute] = value.split(':');
  const day = Math.floor(Number(hour) / 24);
  const clock = String(Number(hour) % 24).padStart(2, '0') + ':' + minute;
  return day ? `${clock} (+${day})` : clock;
}

function timetableSeconds(value) {
  const match = /^(\d+):([0-5]\d):([0-5]\d)$/.exec(value ?? '');
  if (!match) return null;
  // GTFS keeps counting hours after midnight, so 25:00:00 is next-day 01:00.
  return Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3]);
}

function tripDuration(stops) {
  if (stops.length < 2) return null;
  const departure = timetableSeconds(stops[0].departure);
  const arrival = timetableSeconds(stops.at(-1).arrival);
  if (departure === null || arrival === null || arrival < departure) return null;
  const elapsed = arrival - departure;
  return formatDuration(elapsed);
}

function formatDuration(elapsed) {
  const hours = Math.floor(elapsed / 3600);
  const minutes = Math.floor(elapsed / 60) % 60;
  const seconds = elapsed % 60;
  return [
    hours ? `${hours} 小时` : '',
    minutes || !hours && !seconds ? `${minutes} 分钟` : '',
    seconds ? `${seconds} 秒` : ''
  ].filter(Boolean).join(' ');
}

function timetable(stops, parent, renderStop) {
  const table = el('table', null, parent);
  const head = el('tr', null, table.createTHead());
  for (const text of ['车站', '到达', '出发']) el('th', text, head);
  const body = table.createTBody();
  for (const [index, stop] of stops.entries()) {
    const row = el('tr', null, body);
    renderStop(stop, el('td', null, row), index + 1);
    el('td', showTime(stop.arrival), row);
    el('td', showTime(stop.departure), row);
  }
}

function trainNumbers(train) {
  return train.numbers?.length ? train.numbers : [train.number];
}

function formatTrainNumbers(train) {
  return trainNumbers(train).join('/');
}

function showTrip(id, serviceDate, liveLine = false, focusView = followView.trip) {
  if (typeof theaterMode !== 'undefined' && theaterMode.active) theaterMode.setActive(false);
  return updatePanel(async () => {
    const key = encodeURIComponent(id);
    const [trip, displayLegs] = await Promise.all([get('/api/trip/' + key), get('/api/region-live?trip=' + key)]);
    return {...trip, displayLegs};
  }, trip => {
    const label = formatTrainNumbers(trip);
    const endpoints = [trip.origin, trip.destination].filter(Boolean).join(' → ');
    syncShareState({train: label}, `${label}${endpoints ? `（${endpoints}）` : ''}${pageBrandSuffix}`);
    section(label, true, {kind: 'train', id: trip.id, label, sub: endpoints});
    trip.liveLine = liveLine;
    el('p', endpoints, panel);
    if (trip.inferredLegs || trip.displayLegs.length) el('small', '轨迹可能和实际不符，仅供参考。', panel, 'meta');
    trip.matchedPath = matchTrainPath(trip);
    if (typeof lineDiagram !== 'undefined' && typeof extractTripDiagramLines === 'function') {
      const diagLines = extractTripDiagramLines(trip);
      if (diagLines.length === 1) {
        const entry = el('div', null, panel, 'trip-diagram-entry');
        const btn = action(entry, `查看本线运行图 · ${diagLines[0].name}`, () => {
          void lineDiagram.openForTripLine(diagLines[0].name, trip, serviceDate);
        }, 'line-diagram-open-btn trip-diagram-btn');
        btn.id = 'open-trip-diagram';
        btn.dataset.tripDiagramLine = diagLines[0].name;
      } else if (diagLines.length > 1) {
        const entry = el('div', null, panel, 'trip-diagram-entry trip-diagram-strip');
        el('span', '本线运行图', entry, 'trip-diagram-label');
        const chips = el('div', null, entry, 'trip-diagram-chips');
        for (const [idx, dl] of diagLines.entries()) {
          const btn = action(chips, dl.name, () => {
            void lineDiagram.openForTripLine(dl.name, trip, serviceDate);
          }, 'trip-diagram-chip');
          if (idx === 0) btn.id = 'open-trip-diagram';
          btn.dataset.tripDiagramLine = dl.name;
          btn.title = `打开 ${dl.name} 运行图并高亮 ${label}`;
        }
      }
    }
    setRoute(trip, focusView);
    if (routingDebug && trip._debugSummary) {
      const s = trip._debugSummary;
      el('p', `路由诊断：OSM ${s.osmPct.toFixed(1)}% · 单线 ${s.singleKm.toFixed(1)} km · 回退 ${s.fallbackKm.toFixed(1)} km（${s.fallbackSpans} 段）`, panel, 'routing-debug-summary');
    }
    liveTimeline.attachTrip(trip, el('div', null, panel), serviceDate);
    const duration = tripDuration(trip.stops);
    if (duration) {
      const summary = el('p', '全程用时 ', panel, 'trip-duration');
      el('strong', duration, summary);
    }
    if (!trip.geometry && !trip.displayLegs.length) el('p', '该车次没有线路几何，地图用虚线连接有坐标的经停站。', panel, 'meta');
    if (trip.dates.length) {
      const dates = el('details', null, panel);
      el('summary', `快照记录 ${trip.dates.length} 个开行日期`, dates, 'meta');
      el('p', trip.dates.map(d => `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6)}`).join('、'), dates);
    }
    const schedule = el('details', null, panel, 'trip-extra');
    el('summary', '完整时刻表', schedule);
    timetable(trip.stops, schedule, (stop, cell, number) => {
      el('span', number, cell, 'stop-number');
      action(cell, stop.name, () => showStation(stop.id));
      const prev = trip.stops[number - 2];
      if (stop.trainNumber && prev?.trainNumber && stop.trainNumber !== prev.trainNumber) {
        el('span', `改 ${stop.trainNumber}`, cell, 'train-number-change');
      }
    });
  });
}

function setLineRoute(line, points) {
  debugTripStats = null;
  renderRoutingDebugBanner();
  const features = (line.tracks || []).map(coordinates => ({type: 'Feature',
    properties: {railway: true, estimated: false}, geometry: {type: 'LineString', coordinates}}));
  if (line.supplement) features.push({type: 'Feature', properties: {railway: true, estimated: true},
    geometry: {type: 'LineString', coordinates: line.supplement.coordinates}});
  points.forEach((point, index) => {
    const position = point.mapPosition || (hasPosition(point) && toMapCoordinates([point.lon, point.lat]));
    if (position) features.push({type: 'Feature', geometry: {type: 'Point', coordinates: position},
      properties: {railway: true, id: point.stationId || point.kid, name: point.name, number: index + 1,
        endpoint: index === 0 || index === points.length - 1}});
  });
  route = {type: 'FeatureCollection', features};
  refreshRoute();
}

function addStopBadges() {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 52;
  const context = canvas.getContext('2d');
  for (const [id, color] of [['stop-badge', '#7643b5'], ['rail-stop-badge', railOrange]]) {
    context.clearRect(0, 0, 52, 52);
    context.beginPath();
    context.arc(26, 26, 23, 0, Math.PI * 2);
    context.fillStyle = color;
    context.fill();
    context.lineWidth = 4;
    context.strokeStyle = '#fff';
    context.stroke();
    map.addImage(id, context.getImageData(0, 0, 52, 52), {pixelRatio: 2});
  }
  // Put consecutive badges on opposite sides so nearby stops can both be read.
  const badgeOffset = distance => ['case', ['==', ['%', ['get', 'number'], 2], 0],
    ['literal', [0, distance]], ['literal', [0, -distance]]];
  map.addLayer({
    id: 'trip-stop-number', type: 'symbol', source: 'selected-route',
    filter: ['==', '$type', 'Point'],
    layout: {
      'icon-image': ['case', ['has', 'railway'], 'rail-stop-badge', 'stop-badge'],
      'icon-offset': badgeOffset(20),
      'text-offset': badgeOffset(20 / 13),
      'icon-allow-overlap': true,
      'icon-ignore-placement': true,
      'text-allow-overlap': true,
      'text-ignore-placement': true,
      'symbol-sort-key': ['get', 'number'],
      'text-field': ['to-string', ['get', 'number']],
      'text-font': ['Noto Sans Regular'],
      'text-size': 13
    },
    paint: {'text-color': '#fff'}
  });
  map.addLayer({
    id: 'trip-stop-name', type: 'symbol', source: 'selected-route',
    filter: ['==', '$type', 'Point'],
    layout: {
      'text-field': ['get', 'name'],
      'text-font': ['Noto Sans Regular'],
      'text-size': 14,
      'text-variable-anchor': ['left', 'right', 'top', 'bottom', 'top-left', 'top-right', 'bottom-left', 'bottom-right'],
      'text-radial-offset': 1.5,
      'text-justify': 'auto',
      'symbol-sort-key': ['case', ['==', ['get', 'endpoint'], true], 0, ['get', 'number']]
    },
    paint: {'text-color': selectionColor, 'text-halo-color': '#fff', 'text-halo-width': 1.8}
  }, 'trip-stop-number');
}

function formatMainTracks(value) {
  return String(value).replace(/\d+(?=[ \t]*$)/gm, count => {
    if (count === '1') return '单线';
    if (count === '2') return '双线';
    return count + ' 线';
  });
}

function showLine(name, origin = '', station = null, focusView = followView.line) {
  if (typeof theaterMode !== 'undefined' && theaterMode.active) theaterMode.setActive(false);
  clearMapSelection(false);
  const fetchLine = (id, from = '') => get('/api/line/' + encodeURIComponent(id) + (from ? '?from=' + from : ''));
  return updatePanel(async () => {
    const line = await fetchLine(name, origin);
    if (!line.mapUnresolved) return line;
    const candidates = line.candidates || [];
    if (candidates.length === 1) {
      const detail = await fetchLine(candidates[0].id);
      return {...detail, alternativeGtfs: line.gtfsAvailable ? line.name : null,
        tracks: line.tracks?.length ? line.tracks : detail.tracks, mapBounds: line.mapBounds || detail.mapBounds, mapDetail: line.mapDetail || detail.mapDetail};
    }
    if (!candidates.length && line.gtfsAvailable) {
      return {...await fetchLine(line.name, 'gtfs'), tracks: line.tracks, mapBounds: line.mapBounds, mapDetail: line.mapDetail};
    }
    return line;
  }, line => {
    let lineEntity = null;
    if (!line.mapUnresolved) {
      const shareKey = line.missingEid && /^[0-9a-f]{32}$/.test(name) ? name : line.name;
      const curParams = new URLSearchParams(location.search);
      const wantDiag = curParams.get('diagram') === '1';
      const wantDate = wantDiag && /^\d{4}-\d{2}-\d{2}$/.test(curParams.get('date') || '') ? curParams.get('date') : null;
      syncShareState({line: shareKey, ...(wantDiag ? {diagram: '1'} : {}), ...(wantDate ? {date: wantDate} : {})}, `${line.name}${pageBrandSuffix}`);
      const pts = line.points || [];
      const lineSub = pts.length >= 2 ? `${pts[0].name} → ${pts.at(-1).name}` : (line.railType || '');
      lineEntity = {kind: 'line', id: shareKey, label: line.name, sub: lineSub};
    }
    section(line.name, !line.mapUnresolved, lineEntity);
    if (!line.points?.length) setLineRoute(line, []);
    if (line.mapUnresolved) {
      if (focusView && line.mapBounds) fit(line.mapBounds);
      el('p', line.candidates.length ? '请选择要查看的线路区段。' : '本地尚未找到这段轨道对应的线路详情。', panel, 'meta');
      for (const candidate of line.candidates) {
        const button = action(panel, candidate.name, () => showLine(candidate.id, '', station, focusView), 'result');
        if (candidate.origin && candidate.destination) el('small', candidate.origin + ' → ' + candidate.destination, button);
      }
      if (line.gtfsAvailable) action(panel, '查看 GTFS 同名站序', () => showLine(line.name, 'gtfs', station, focusView));
      return;
    }
    if (line.alternativeGtfs) action(panel, '查看 GTFS 同名站序', () => showLine(line.alternativeGtfs, 'gtfs', station, focusView));
    if (line.sourceStale) el('p', '原站刷新失败，当前展示上一次成功取得的线路详情。', panel, 'meta');
    const points = line.points;
    if (points.length) el('p', `${points[0].name} → ${points.at(-1).name}`, panel);
    if (station?.kid && line.infrastructure && !points.some(point => point.kid === station.kid)) {
      el('p', `原站的${station.name}站卡列出了这条线路，线路详情的站序中未列出本站。`, panel, 'meta');
    }
    const details = line.infrastructure;
    const facts = el('dl', null, panel, 'station-facts line-facts');
    for (const [label, value] of [
      ['铁路类型', line.railType === 'LINK' ? '联络线' : line.railType || '未收录'],
      ['正线数', formatMainTracks(details?.lines ?? '未收录')],
      ['电气化', details?.electrification ?? '未收录'],
      ['设计时速', line.facts?.designSpeed || details?.design_speed || '未收录'],
      [line.facts?.lengthKm ? '全线长度' : '线路表末端里程',
        line.facts?.lengthKm ? `${line.facts.lengthKm.toLocaleString()} km` : points.at(-1)?.mileage],
      ['沿线站点', points.length || null]
    ]) {
      if (!value) continue;
      const item = el('div', null, facts);
      el('dt', label, item);
      el('dd', value, item);
    }
    const safeSourceUrl = safeExternalUrl(line.facts?.sourceUrl);
    if (safeSourceUrl) {
      const source = el('a', line.facts.sourceName || safeSourceUrl, el('p', '资料来源：', panel, 'meta'));
      source.href = safeSourceUrl;
      source.target = '_blank';
      source.rel = 'noopener noreferrer';
    }
    if (line.additionalStations?.length) {
      const extra = el('details', null, panel);
      el('summary', '站卡另有接入 · ' + line.additionalStations.length + ' 站', extra);
      el('p', '这些站卡列出了本线，线路详情未给出它们的站序。', extra, 'meta');
      for (const point of line.additionalStations) action(extra, point.name, () => showStation(point.kid));
    }
    el('h3', '沿线站点', panel);
    if (!points.length) {
      if (focusView && line.mapBounds) fit(line.mapBounds);
      el('p', line.missingEid ? '原站站卡列出了这条线路，本地尚未取得该线路 ID 的详情。' : '本地线路资料尚未收录站序。', panel, 'meta');
      return;
    }
    if (line.gtfsPoints.length) {
      const gtfs = line.gtfsPoints;
      el('p', `CNRails 站序：${points[0].name} → ${points.at(-1).name}。GTFS 站序：${gtfs[0].name} → ${gtfs.at(-1).name}。可切换比较。`, panel, 'meta');
    }
    for (const part of line.sections || []) {
      action(panel, part.label, () => showLine(part.id), 'station-filter');
    }
    if (!line.tracks?.length) el('p', '此线路暂无已匹配的底图轨道，地图标出可定位的沿线站点。', panel, 'meta');
    if (line.supplement) el('p', '橙色虚线按 ' + line.supplement.train + ' 的径路补绘。', panel, 'meta');
    const split = points.some(point => point.section);
    el('p', split ? '按区段显示站序，里程各段独立起算。' : line.sequenceSource === 'gtfs' ? '按 GTFS 配套线路表的站序显示。' :
      '按线路里程排列，包含线路所。点站名可打开站卡。', panel, 'meta');
    const choices = line.gtfsPoints.length ? el('div', null, panel, 'station-filters') : null;
    if (focusView && map) {
      const bounds = new mapboxgl.LngLatBounds(line.mapBounds || undefined);
      for (const point of points) {
        const position = point.mapPosition || (hasPosition(point) && toMapCoordinates([point.lon, point.lat]));
        if (position) bounds.extend(position);
      }
      if (!bounds.isEmpty()) fit(bounds, line.mapDetail ? 12 : 8);
    }
    const lists = el('div', null, panel);
    function renderPoints(items) {
      setLineRoute(line, items);
      lists.replaceChildren();
      let list;
      for (const [index, point] of items.entries()) {
        if (!list || point.section !== items[index - 1].section) {
          if (point.section) el('h4', point.section, lists, 'line-section-heading');
          list = el('ol', null, lists, 'line-station-list');
          list.start = index + 1;
        }
        const item = el('li', null, list);
        el('span', index + 1, item, 'stop-number');
        const detail = el('div', null, item);
        if (point.stationId) action(detail, point.name, () => showStation(point.stationId));
        else el('strong', point.name, detail);
        if (point.region) el('small', point.region, detail);
        if (point.mileage) el('span', point.mileage, item, 'line-mileage');
      }
      if (typeof lineDiagram !== 'undefined') lineDiagram.attachToLinePanel(line, items, panel);
    }
    if (choices) {
      choices.setAttribute('role', 'group');
      choices.setAttribute('aria-label', '站序来源');
      for (const [label, items] of [['CNRails 站序', points], ['GTFS 站序', line.gtfsPoints]]) {
        const button = action(choices, `${label} ${items.length}`, () => {
          for (const option of choices.children) option.setAttribute('aria-pressed', String(option === button));
          renderPoints(items);
        });
        button.setAttribute('aria-pressed', String(items === points));
      }
    }
    renderPoints(points);
  });
}
