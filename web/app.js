'use strict';

const panel = document.querySelector('#panel');
const form = document.querySelector('#search');
const query = document.querySelector('#query');
const sidebar = document.querySelector('#sidebar');
const aboutToggle = document.querySelector('#about-toggle');
const aboutPanel = document.querySelector('#about-panel');
const sidebarToggle = document.querySelector('#sidebar-toggle');
const searchToggle = document.querySelector('#search-toggle');
const stationViewButtons = sidebar.querySelectorAll('[data-station-view]');
const national = [[69, 18], [135, 56]];
let panelVersion = 0;
const defaultPageTitle = document.title;
const pageBrandSuffix = ' · 中国铁路实况';
const shareQueryKeys = ['train', 'trip', 'date', 'station', 'line', 'q', 'spot', 'diagram'];
const routingDebug = new URLSearchParams(location.search).get('debug') === 'routing';
const routingDebugPill = document.querySelector('#routing-debug-pill');
let debugViewportStats = null;
let debugTripStats = null;

function renderRoutingDebugBanner() {
  if (!routingDebug || !routingDebugPill) return;
  routingDebugPill.hidden = false;
  routingDebugPill.replaceChildren();
  const legend = el('div', null, routingDebugPill, 'debug-legend');
  el('span', 'OSM双线', legend, 'debug-swatch sw-double');
  el('span', 'OSM单线', legend, 'debug-swatch sw-single');
  el('span', '回退(flags=0)', legend, 'debug-swatch sw-fallback');
  if (debugViewportStats) {
    const {total, fallback, single, sampleNumbers} = debugViewportStats;
    const sampleText = sampleNumbers?.length ? `（${sampleNumbers.join('、')}${fallback > sampleNumbers.length ? ' 等' : ''}）` : '';
    el('div', `视野实况：共 ${total} 趟 · 回退 ${fallback} 趟${sampleText} · 单线 ${single} 趟`, routingDebugPill);
  } else {
    el('div', '视野实况：放大地图至 z≥5.5 查看区域回退标记', routingDebugPill);
  }
  if (debugTripStats) {
    const {label, totalKm, osmPct, singleKm, fallbackKm, fallbackSpans} = debugTripStats;
    el('div', `${label}：全长 ${totalKm.toFixed(1)} km · OSM ${osmPct.toFixed(1)}% · 单线 ${singleKm.toFixed(1)} km · 回退 ${fallbackKm.toFixed(1)} km（${fallbackSpans} 段）`, routingDebugPill);
  }
}

window.updateRoutingDebugViewport = stats => {
  debugViewportStats = stats;
  renderRoutingDebugBanner();
};
if (routingDebug) renderRoutingDebugBanner();

function hasSelectionParam(params) {
  return ['trip', 'train', 'station', 'line', 'q', 'spot'].some(key => params.get(key)?.trim());
}

function syncShareState(selection = null, title = defaultPageTitle) {
  if (!selection?.spot && typeof railSpotter !== 'undefined') railSpotter.clear();
  document.title = title || defaultPageTitle;
  try {
    const url = new URL(location.href);
    for (const key of shareQueryKeys) url.searchParams.delete(key);
    if (selection) {
      for (const [key, value] of Object.entries(selection)) {
        if (value) url.searchParams.set(key, value);
      }
    }
    if (url.href !== location.href) history.replaceState(null, '', url);
  } catch {
    // Keep panel rendering functional even in restricted URL contexts.
  }
}
let route = {type: 'FeatureCollection', features: []};
let selectedStation = null;
const emptyStation = {type:'FeatureCollection',features:[]};

function clearStationHighlight() {
  document.querySelector('#station-board')?.remove();
  setStationView('details');
  if (!selectedStation) return;
  selectedStation=null;
  stationSymbols.select();
}
let map;
const followView = {line: true, station: true, trip: true, autoFollow: false};

let showTrains = true;
const trainLabels = {next:true, destination:false};

// Keep captions upright and above the carriage as traffic density changes.
const liveTrainLabelPlacement = {
  'text-anchor':'bottom','text-offset':[0,-0.85],
  'text-allow-overlap':true,'text-ignore-placement':true
};

function trainLabel(number, next, destination) {
  let label=number;
  if (trainLabels.next && next) label+='\n-> '+next;
  if (trainLabels.destination && destination && destination!==next) label+='\n--> '+destination;
  return label;
}

function runLabel(run, seconds, activeStop=null) {
  const num=activeRunNumber(run,seconds);
  if (activeStop) {
    const rem=Math.max(0,Math.ceil(activeStop[2]-seconds));
    const mm=String(Math.floor(rem/60)).padStart(2,'0'), ss=String(rem%60).padStart(2,'0');
    let label=num+'\n\u505c\u9760 \u00b7 '+mm+':'+ss;
    if (trainLabels.destination && run.destination) label+='\n--> '+run.destination;
    return label;
  }
  return trainLabel(num,run.arrivals.find(([arrival])=>arrival>seconds)?.[1],run.destination);
}

function setupMapSettings() {
  const dialog = document.querySelector('#map-settings');
  const legend=document.querySelector('#train-class-legend');
  for (const [prefix,[name,color]] of Object.entries(trainClasses)) {
    el('span',prefix+' · '+name,legend).style.setProperty('--traffic',color);
  }
  el('span','纯数字车次',legend).style.setProperty('--traffic',ordinaryTrainColor);
  const storageKey = 'rails.followView';
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    for (const key of Object.keys(followView)) {
      if (typeof saved?.[key] === 'boolean') followView[key] = saved[key];
    }
  } catch {
    // Browsers can disable storage. Keep the switches usable for this page.
  }
  for (const input of dialog.querySelectorAll('[data-follow]')) {
    const key = input.dataset.follow;
    input.checked = followView[key];
    input.addEventListener('change', () => {
      followView[key] = input.checked;
      try {
        localStorage.setItem(storageKey, JSON.stringify(followView));
      } catch {
        // The in-memory preference already applies.
      }
    });
  }
  const trainSwitch=dialog.querySelector('#map-show-trains');
  const trainKey='rails.showTrains';
  try { showTrains=localStorage.getItem(trainKey)!=='false'; } catch {}
  trainSwitch.checked=showTrains;
  trainSwitch.onchange=()=>{
    showTrains=trainSwitch.checked;
    try { localStorage.setItem(trainKey,String(showTrains)); } catch {}
    liveTimeline.trainCamera?.draw(true);
    regionLive.tick(liveTimeline.time(),true);
  };
  for (const input of dialog.querySelectorAll('[data-train-label]')) {
    const key=input.dataset.trainLabel;
    try {
      const saved=localStorage.getItem('rails.trainLabels.'+key);
      if (saved!==null) trainLabels[key]=saved==='true';
    } catch {}
    input.checked=trainLabels[key];
    input.onchange=()=>{
      trainLabels[key]=input.checked;
      try { localStorage.setItem('rails.trainLabels.'+key,String(input.checked)); } catch {}
      const t=liveTimeline.time();
      regionLive.tick(t,true);
    };
  }
  const boardSwitch=dialog.querySelector('#map-departure-board');
  const boardKey='rails.showDepartureBoard';
  try { boardSwitch.checked=localStorage.getItem(boardKey)!=='false'; } catch {}
  boardSwitch.onchange=()=>{
    try { localStorage.setItem(boardKey,String(boardSwitch.checked)); } catch {}
    regionLive.tick(liveTimeline.time(),true);
  };
  document.querySelector('#open-map-settings').onclick = () => dialog.showModal();
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close();
  });
  if (typeof themeControl !== 'undefined') themeControl.bindControls();
}

setupMapSettings();

function el(tag, text, parent, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  if (parent) parent.append(node);
  return node;
}

function action(parent, text, callback, className) {
  const button = el('button', text, parent, className);
  button.type = 'button';
  button.onclick = callback;
  return button;
}

async function get(path, options) {
  if (window.staticRailData && path.startsWith('/api/')) return staticRailData.get(path);
  const response = await fetch(path, options);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

function mobileFocusShift() {
  return sidebar.dataset.window === 'info' && matchMedia('(max-width:680px)').matches
    ? map.getCanvas().clientHeight / 6 : 0;
}

function mapPadding() {
  const shift = mobileFocusShift();
  if (shift) return {left:24, right:24, top:24, bottom:24 + 2*shift};
  return sidebar.dataset.window === 'info' && window.innerWidth > 680
    ? {left: 410, right: 36, top: 30, bottom: 36}
    : 24;
}

function setPanelWindow(view) {
  if (view !== 'info') resetSheet(false);
  sidebar.dataset.window = view;
  sidebar.hidden = view === 'closed' || view === 'about';
  aboutPanel.hidden = view !== 'about';
  aboutToggle.setAttribute('aria-expanded', String(view === 'about'));
  sidebar.setAttribute('aria-label', view === 'search' ? '搜索' : '信息');
  sidebarToggle.setAttribute('aria-expanded', String(view === 'info'));
  searchToggle.setAttribute('aria-expanded', String(view === 'search'));
  if (view !== 'search' && document.activeElement === query) query.blur();
}

function closeInfoPanel() {
  setPanelWindow('closed');
  sidebarToggle.focus({preventScroll:true});
}

document.querySelector('#sheet-minimize').onclick = closeInfoPanel;

function setStationView(view) {
  sidebar.dataset.stationView = view;
  for (const button of stationViewButtons) {
    button.setAttribute('aria-pressed', String(button.dataset.stationView === view));
  }
}

for (const button of stationViewButtons) {
  button.onclick = () => setStationView(button.dataset.stationView);
}

sidebarToggle.onclick = () => {
  if (sidebar.dataset.window === 'search') clearMapSelection();
  setPanelWindow(sidebar.dataset.window === 'info' ? 'closed' : 'info');
};
aboutToggle.onclick = () => {
  const open = sidebar.dataset.window !== 'about';
  clearMapSelection();
  if (open) setPanelWindow('about');
};
searchToggle.onclick = () => {
  const open = sidebar.dataset.window !== 'search';
  clearMapSelection();
  if (open) {
    setPanelWindow('search');
    query.focus({preventScroll: true});
  }
};

function fit(bounds, maxZoom = 8) {
  if (map) map.fitBounds(bounds, {padding: mapPadding(), maxZoom, duration: 450});
}

function refreshRoute() {
  const source = map && map.getSource('selected-route');
  if (source) source.setData(route);
}

function hasPosition(stop) {
  return Number.isFinite(stop.lon) && Number.isFinite(stop.lat) && (!stop.coordinateQuality || stop.coordinateQuality === 'reference');
}

function setRoute(trip, focusView = followView.trip) {
  const stops = trip.stops.map((stop, index) => ({...stop, number: index + 1,
    position: trip.matchedPath?.stops[index].at != null
      ? toMapCoordinates(trip.matchedPath.path.point(trip.matchedPath.stops[index].at))
      : stop.mapPosition || (hasPosition(stop) && toMapCoordinates([stop.lon, stop.lat]))})).filter(stop => stop.position);
  route = {type: 'FeatureCollection', features: []};
  function addLine(coordinates,estimated,debugState=null) {
    if (coordinates.length>=2) {
      const properties = debugState ? {estimated, debugState} : {estimated};
      route.features.push({type:'Feature',properties,geometry:{type:'LineString',coordinates}});
    }
  }
  debugTripStats = null;
  if (routingDebug) {
    let totalM = 0, osmM = 0, singleM = 0, fallbackM = 0, fallbackSpans = 0;
    const spanState = flags => !(flags & 2) ? 'fallback' : (flags & 1) ? 'double' : 'single';
    const recordLen = (lenM, state) => {
      totalM += lenM;
      if (state === 'fallback') { fallbackM += lenM; fallbackSpans += 1; }
      else { osmM += lenM; if (state === 'single') singleM += lenM; }
    };
    const polyDistM = pts => {
      let s = 0;
      for (let i = 1; i < pts.length; i++) {
        const dx = (pts[i][0] - pts[i - 1][0]) * Math.cos((pts[i][1] + pts[i - 1][1]) * Math.PI / 360) * 111320;
        const dy = (pts[i][1] - pts[i - 1][1]) * 111320;
        s += Math.hypot(dx, dy);
      }
      return s;
    };
    const rawGeom = trip.geometry || [];
    const spans = trip.trackSpans || [];
    if (rawGeom.length >= 2 && spans.length) {
      for (const sp of spans) {
        const i0 = Math.max(0, sp[0]), i1 = Math.min(rawGeom.length - 1, sp[1]);
        if (i1 <= i0) continue;
        const slice = rawGeom.slice(i0, i1 + 1);
        const state = spanState(sp[4] || 0);
        const lenM = Math.max(0, (sp[3] ?? 0) - (sp[2] ?? 0)) || polyDistM(slice);
        recordLen(lenM, state);
        addLine(slice.map(toMapCoordinates), state === 'fallback', state);
      }
    } else if (rawGeom.length >= 2) {
      const state = trip.osmRouted ? (trip.directedTrack ? 'double' : 'single') : 'fallback';
      recordLen(polyDistM(rawGeom), state);
      addLine(rawGeom.map(toMapCoordinates), state === 'fallback', state);
    }
    for (const leg of trip.displayLegs || []) {
      if (!leg.path || leg.path.length < 2) continue;
      const state = leg.osmRouted ? (leg.directedTrack ? 'double' : 'single') : 'fallback';
      const lenM = Math.max(0, leg.path.at(-1)[0] - leg.path[0][0]);
      recordLen(lenM, state);
      addLine(leg.path.map(([,x,y])=>toMapCoordinates([x,y])), true, state);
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
  } else if (trip.displayLegs?.length || trip.inferredLegs) {
    const overrides=new Map((trip.displayLegs || []).map(leg=>[leg.seq,leg]));
    for (let seq=0;seq<trip.stops.length-1;seq++) {
      const leg=overrides.get(seq);
      if (leg) {
        addLine(leg.path.map(([,x,y])=>toMapCoordinates([x,y])),true);
      } else if (trip.inferredLegs) {
        const span=trip.inferredLegs[seq];
        if (span) {
          const matched=trip.matchedPath?.stops;
          const a=matched?.[seq]?.at, b=matched?.[seq+1]?.at;
          if (trip.matchedPath?.path?.betweenPieces && a!=null && b!=null && b>a) {
            for (const coords of trip.matchedPath.path.betweenPieces(a,b)) addLine(coords.map(toMapCoordinates),true);
          } else {
            addLine(trip.geometry.slice(span[0],span[1]+1).map(toMapCoordinates),true);
          }
        }
      } else if (trip.matchedPath) {
        const {path,stops:matched}=trip.matchedPath;
        const a=matched[seq].at,b=matched[seq+1].at;
        if (a!==null && b!==null && b>a) {
          for (const coords of path.betweenPieces(a,b)) addLine(coords.map(toMapCoordinates),false);
        }
      }
    }
  } else if (trip.matchedPath?.stops[0].at!=null && trip.matchedPath.stops.at(-1).at!=null) {
    const {path,stops:matched}=trip.matchedPath;
    for (const coords of path.betweenPieces(matched[0].at,matched.at(-1).at)) addLine(coords.map(toMapCoordinates),false);
  } else if (trip.matchedPath?.path?.pieces?.length) {
    for (const piece of trip.matchedPath.path.pieces) addLine(piece.map(([,x,y])=>toMapCoordinates([x,y])),false);
  } else {
    addLine(trip.geometry ? trip.geometry.map(toMapCoordinates) : stops.map(s=>s.position),!trip.geometry);
  }
  const line=route.features.flatMap(f=>f.geometry.coordinates);
  for (const stop of stops) {
    route.features.push({type: 'Feature', properties: {name: stop.name, id: stop.id, number: stop.number},
      geometry: {type: 'Point', coordinates: stop.position}});
  }
  refreshRoute();
  if (map && (trip.liveLine==='catalog' || focusView) && trip.liveLine!=='region' && line.length) {
    const bounds = line.concat(stops.map(stop=>stop.position)).reduce((box, point) => box.extend(point), new mapboxgl.LngLatBounds());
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

function section(text, shareable = false) {
  panel.replaceChildren();
  if (!shareable) {
    syncShareState(null);
    el('h2', text, panel);
    return;
  }
  const heading = el('div', null, panel, 'panel-heading');
  el('h2', text, heading);
  const share = action(heading, '分享', async () => {
    const shareUrl = location.href;
    let copied = false;
    try {
      await navigator.clipboard?.writeText(shareUrl);
      copied = Boolean(navigator.clipboard);
    } catch {}
    if (!copied) {
      const input = document.createElement('textarea');
      input.value = shareUrl;
      input.setAttribute('readonly', '');
      input.style.position = 'fixed';
      input.style.opacity = '0';
      document.body.append(input);
      input.select();
      try { copied = document.execCommand('copy'); } catch {}
      input.remove();
    }
    share.textContent = copied ? '已复制' : '复制失败';
    share.dataset.copied = String(copied);
    clearTimeout(share._resetTimer);
    share._resetTimer = setTimeout(() => {
      share.textContent = '分享';
      delete share.dataset.copied;
    }, 1800);
  }, 'share-link');
  share.title = '复制当前深链';
  share.setAttribute('aria-label', `复制 ${text} 的分享链接`);
}

function loadingIndicator() {
  const indicator = el('span', '加载中', null, 'loading-indicator');
  indicator.setAttribute('role', 'status');
  return indicator;
}

async function updatePanel(load, render, view = 'info') {
  clearStationHighlight();
  liveTimeline.detachTrip();
  const version = ++panelVersion;
  panel.replaceChildren(loadingIndicator());
  panel.scrollTop = 0;
  setPanelWindow(view);
  try {
    const result = await load();
    if (version === panelVersion) render(result);
  } catch (error) {
    if (version === panelVersion) {
      syncShareState(null);
      panel.replaceChildren(el('p', `读取失败（${error.message}）`));
    }
  }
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

function showTrip(id, serviceDate, liveLine=false, focusView=followView.trip) {
  return updatePanel(async () => {
    const key=encodeURIComponent(id);
    const [trip,displayLegs]=await Promise.all([get('/api/trip/'+key),get('/api/region-live?trip='+key)]);
    return {...trip,displayLegs};
  }, trip => {
    const label = formatTrainNumbers(trip);
    const endpoints = [trip.origin, trip.destination].filter(Boolean).join(' → ');
    syncShareState({train: label}, `${label}${endpoints ? `（${endpoints}）` : ''}${pageBrandSuffix}`);
    section(label, true);
    trip.liveLine=liveLine;
    el('p', endpoints, panel);
    if (trip.inferredLegs || trip.displayLegs.length) el('small','轨迹可能和实际不符，仅供参考。',panel,'meta');
    trip.matchedPath = matchTrainPath(trip);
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
      el('p', trip.dates.map(d => `${d.slice(0,4)}-${d.slice(4,6)}-${d.slice(6)}`).join('、'), dates);
    }
    const schedule=el('details',null,panel,'trip-extra');
    el('summary','完整时刻表',schedule);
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

const railOrange = '#bf510b';
const selectionColor = ['case', ['has', 'railway'], railOrange, '#7643b5'];

function setLineRoute(line, points) {
  debugTripStats = null;
  renderRoutingDebugBanner();
  const features = (line.tracks || []).map(coordinates => ({type:'Feature',
    properties:{railway:true, estimated:false}, geometry:{type:'LineString',coordinates}}));
  if (line.supplement) features.push({type:'Feature', properties:{railway:true, estimated:true},
    geometry:{type:'LineString',coordinates:line.supplement.coordinates}});
  points.forEach((point,index) => {
    const position=point.mapPosition || (hasPosition(point) && toMapCoordinates([point.lon,point.lat]));
    if (position) features.push({type:'Feature', geometry:{type:'Point',coordinates:position},
      properties:{railway:true, id:point.stationId || point.kid, name:point.name, number:index+1,
        endpoint:index===0 || index===points.length-1}});
  });
  route = {type:'FeatureCollection',features};
  refreshRoute();
}

function addStopBadges() {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 52;
  const context = canvas.getContext('2d');
  for (const [id,color] of [['stop-badge','#7643b5'],['rail-stop-badge',railOrange]]) {
    context.clearRect(0,0,52,52);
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
      'icon-image': ['case',['has','railway'],'rail-stop-badge','stop-badge'],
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
  clearMapSelection(false);
  const fetchLine = (id, from = '') => get('/api/line/' + encodeURIComponent(id) + (from ? '?from=' + from : ''));
  return updatePanel(async () => {
    const line = await fetchLine(name, origin);
    if (!line.mapUnresolved) return line;
    const candidates = line.candidates || [];
    if (candidates.length === 1) {
      const detail = await fetchLine(candidates[0].id);
      return {...detail, alternativeGtfs:line.gtfsAvailable ? line.name : null,
        tracks:line.tracks?.length ? line.tracks : detail.tracks, mapBounds:line.mapBounds || detail.mapBounds, mapDetail:line.mapDetail || detail.mapDetail};
    }
    if (!candidates.length && line.gtfsAvailable) {
      return {...await fetchLine(line.name, 'gtfs'), tracks:line.tracks, mapBounds:line.mapBounds, mapDetail:line.mapDetail};
    }
    return line;
  }, line => {
    if (!line.mapUnresolved) {
      const shareKey = line.missingEid && /^[0-9a-f]{32}$/.test(name) ? name : line.name;
      const curParams = new URLSearchParams(location.search);
      const wantDiag = curParams.get('diagram') === '1';
      const wantDate = wantDiag && /^\d{4}-\d{2}-\d{2}$/.test(curParams.get('date') || '') ? curParams.get('date') : null;
      syncShareState({line: shareKey, ...(wantDiag ? {diagram: '1'} : {}), ...(wantDate ? {date: wantDate} : {})}, `${line.name}${pageBrandSuffix}`);
    }
    section(line.name, !line.mapUnresolved);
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
    if (line.facts?.sourceUrl) {
      const source = el('a', line.facts.sourceName, el('p', '资料来源：', panel, 'meta'));
      source.href = line.facts.sourceUrl;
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
    if (!line.tracks?.length) el('p','此线路暂无已匹配的底图轨道，地图标出可定位的沿线站点。',panel,'meta');
    if (line.supplement) el('p', '橙色虚线按 ' + line.supplement.train + ' 的径路补绘。', panel,'meta');
    const split = points.some(point => point.section);
    el('p', split ? '按区段显示站序，里程各段独立起算。' : line.sequenceSource === 'gtfs' ? '按 GTFS 配套线路表的站序显示。' :
      '按线路里程排列，包含线路所。点站名可打开站卡。', panel, 'meta');
    const choices = line.gtfsPoints.length ? el('div', null, panel, 'station-filters') : null;
    if (focusView && map) {
      const bounds=new mapboxgl.LngLatBounds(line.mapBounds || undefined);
      for (const point of points) {
        const position=point.mapPosition || (hasPosition(point) && toMapCoordinates([point.lon,point.lat]));
        if (position) bounds.extend(position);
      }
      if (!bounds.isEmpty()) fit(bounds,line.mapDetail ? 12 : 8);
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

function search(term, stationPosition) {
  term = term.trim();
  if (!term) return;
  clearMapSelection();
  query.value = term;
  query.blur();
  const params = new URLSearchParams({q: term});
  if (stationPosition) params.set('scope', 'station');
  updatePanel(() => get('/api/search?' + params), results => {
    if (stationPosition) {
      const matches = results.stations.filter(station => station.name === term);
      if (matches.length) {
        const nearest = matches.reduce((best, station) =>
          stationDistance(station, stationPosition) < stationDistance(best, stationPosition) ? station : best);
        showStation(nearest.id);
        return;
      }
    }
    const upper = term.toUpperCase();
    const exact = results.trains.filter(train =>
      formatTrainNumbers(train).toUpperCase() === upper ||
      trainNumbers(train).some(num => num.toUpperCase() === upper));
    if (!stationPosition && exact.length === 1) {
      showTrip(exact[0].id);
      return;
    }
    const exactLines = results.lines.filter(line =>
      [line.name, ...line.aliases].some(name => name.toLowerCase() === term.toLowerCase()));
    if (exactLines.length === 1 && !results.stations.some(station => station.name === term)) {
      showLine(exactLines[0].id);
      return;
    }
    section('搜索结果');
    if (!results.trains.length && !results.stations.length && !results.lines.length) {
      el('p', `找不到「${term}」。可尝试车次前缀、车站名或线路名。`, panel);
    }
    if (results.trains.length) {
      el('h3', '车次', panel);
      for (const train of results.trains) {
        const button = action(panel, formatTrainNumbers(train), () => showTrip(train.id), 'result');
        el('small', [train.origin, train.destination].filter(Boolean).join(' → '), button);
      }
    }
    if (results.stations.length) {
      el('h3', '车站', panel);
      const counts = new Map();
      for (const station of results.stations) counts.set(station.name, (counts.get(station.name) || 0) + 1);
      for (const station of results.stations) {
        const button = action(panel, station.name, () => showStation(station.id), 'result');
        if (counts.get(station.name) > 1) {
          const context = station.sourceOnly ? ['原站站卡', station.location] : ['时刻表', station.id];
          el('small', context.filter(Boolean).join(' · '), button);
        }
      }
    }
    if (results.lines.length) {
      el('h3', '线路', panel);
      for (const line of results.lines) {
        const button = action(panel, line.name, () => showLine(line.id), 'result');
        if (line.id.startsWith('map:')) el('small', '底图轨道', button);
        if (line.origin && line.destination) el('small', `${line.origin} → ${line.destination}`, button);
      }
    }
  }, stationPosition ? 'info' : 'search');
}

form.onsubmit = event => { event.preventDefault(); search(query.value); };
function clearMapSelection(resetShare = true) {
  if (typeof railSpotter !== 'undefined') railSpotter.clear();
  if (resetShare) syncShareState(null);
  setPanelWindow('closed');
  if (!panel.hasChildNodes() && !selectedStation && !route.features.length) return;
  map?.stop();
  ++panelVersion;
  panel.replaceChildren();
  liveTimeline.detachTrip();
  clearStationHighlight();
  debugTripStats = null;
  renderRoutingDebugBanner();
  route = {type: 'FeatureCollection', features: []};
  refreshRoute();
  liveTimeline.refreshPausedMap();
}

function ensureSelectedTrainSource() {
  if (!map?.getLayer('trip-stop-name')) return null;
  const existing=map.getSource('selected-train');
  if (existing) return existing;
  map.addSource('selected-train',{type:'geojson',data:{type:'FeatureCollection',features:[]}});
  if (routingDebug) {
    map.addLayer({id:'selected-train-debug-fallback',type:'circle',source:'selected-train',
      filter:['all',['==','fallback',true],['==','parked',false],['!has','car']],
      paint:{'circle-radius':14,'circle-color':'#ff00cc','circle-opacity':0.3,'circle-stroke-width':3,'circle-stroke-color':'#ff00cc'}},'trip-stop-name');
  }
  // Station ink paints over the train only where their pixels actually meet.
  map.addLayer({id:'selected-train-heading',type:'symbol',source:'selected-train',
    filter:['any',['==','parked',false],['==','parkedConsist',true]],layout:{
      'icon-image':['case',['==',['get','parked'],true],trainBodyIcon('#7643b5',true),trainBodyIcon('#7643b5',false)],
      'icon-size':selectedTrainScale,'icon-rotate':['get','bearing'],
      'icon-rotation-alignment':'map','icon-allow-overlap':true,'icon-ignore-placement':true
    },paint:{'icon-opacity':['coalesce',['get','opacity'],1]}},'trip-stop-name');
  map.addLayer({id:'selected-train-caption',type:'symbol',source:'selected-train',filter:['has','caption'],layout:{
    'text-field':['get','caption'],'text-font':['Noto Sans Regular'],'text-size':12,
    ...liveTrainLabelPlacement,'text-max-width':128
  },paint:{'text-color':'#492571','text-halo-color':'white','text-halo-width':1.6,'text-opacity':['coalesce',['get','opacity'],1]}},stationSymbols.nameLayers[0]);
  if (typeof themeControl !== 'undefined') themeControl.applyToMap(map);
  return map.getSource('selected-train');
}

function bindMiddleButtonCamera(targetMap) {
  const canvas=targetMap.getCanvas();
  let gesture;
  canvas.addEventListener('pointerdown', event=>{
    if (event.pointerType!=='mouse' || event.button!==1) return;
    event.preventDefault();
    canvas.setPointerCapture(event.pointerId);
    gesture={id:event.pointerId,x:event.clientX,y:event.clientY,started:false};
  });
  canvas.addEventListener('pointermove', event=>{
    if (!gesture || event.pointerId!==gesture.id || !(event.buttons & 4)) return;
    const dx=event.clientX-gesture.x, dy=event.clientY-gesture.y;
    if (!dx && !dy) return;
    if (!gesture.started) {
      liveTimeline.trainCamera?.detachCamera();
      targetMap.stop();
      gesture.started=true;
    }
    gesture.x=event.clientX;
    gesture.y=event.clientY;
    targetMap.jumpTo({bearing:targetMap.getBearing()-dx*0.12,
      pitch:Math.max(targetMap.getMinPitch(),Math.min(targetMap.getMaxPitch(),targetMap.getPitch()+dy*0.096))});
  });
  canvas.addEventListener('lostpointercapture',()=>{ gesture=null; });
  canvas.addEventListener('auxclick',event=>{ if (event.button===1) event.preventDefault(); });
}

async function openSelectionFromParams(params, focusView) {
  const rawDate = params.get('date')?.trim();
  const serviceDate = /^\d{4}-\d{2}-\d{2}$/.test(rawDate || '') ? rawDate : undefined;
  const tripParam = params.get('trip')?.trim();
  if (tripParam) {
    try {
      await get('/api/trip/' + encodeURIComponent(tripParam));
      await showTrip(tripParam, serviceDate, false, focusView);
      return;
    } catch {}
    if (focusView) fit(national);
    search(tripParam);
    return;
  }
  const trainParam = params.get('train')?.trim();
  if (trainParam) {
    try {
      const results = await get('/api/search?' + new URLSearchParams({q: trainParam}));
      const upper = trainParam.toUpperCase();
      const exact = results.trains.filter(train =>
        formatTrainNumbers(train).toUpperCase() === upper ||
        trainNumbers(train).some(num => num.toUpperCase() === upper));
      if (exact.length) {
        const chosen = exact.find(train => train.id.includes('-day')) || exact[0];
        await showTrip(chosen.id, serviceDate, false, focusView);
        return;
      }
    } catch {}
    try {
      await get('/api/trip/' + encodeURIComponent(trainParam));
      await showTrip(trainParam, serviceDate, false, focusView);
      return;
    } catch {}
    if (focusView) fit(national);
    search(trainParam);
    return;
  }
  const stationParam = params.get('station')?.trim();
  if (stationParam) {
    if (/^[A-Za-z0-9_-]+$/.test(stationParam)) {
      const candidate = /^[a-z]{3}$/i.test(stationParam) ? stationParam.toUpperCase() : stationParam;
      try {
        await get('/api/station/' + encodeURIComponent(candidate));
        await showStation(candidate, focusView);
        return;
      } catch {}
    }
    try {
      const stripped = stationParam.length > 2 && stationParam.endsWith('站')
        ? stationParam.slice(0, -1) : stationParam;
      const results = await get('/api/search?' + new URLSearchParams({q: stripped, scope: 'station'}));
      const match = results.stations.find(s => s.name === stationParam)
        || results.stations.find(s => s.name === stripped);
      if (match) {
        await showStation(match.id, focusView);
        return;
      }
    } catch {}
    if (focusView) fit(national);
    search(stationParam);
    return;
  }
  const lineParam = params.get('line')?.trim();
  if (lineParam) {
    const candidates = [lineParam];
    if (lineParam.endsWith('高铁')) candidates.push(lineParam.slice(0, -2) + '高速线', lineParam.slice(0, -2) + '高速');
    else if (lineParam.endsWith('高速铁路')) candidates.push(lineParam.slice(0, -4) + '高速线');
    for (const candidate of candidates) {
      try {
        const direct = await get('/api/line/' + encodeURIComponent(candidate));
        if (direct && (direct.points?.length || direct.tracks?.length || direct.mapBounds || direct.candidates?.length)) {
          await showLine(candidate, '', null, focusView);
          return;
        }
      } catch {}
    }
    for (const candidate of candidates) {
      try {
        const results = await get('/api/search?' + new URLSearchParams({q: candidate}));
        const lower = candidate.toLowerCase();
        const match = results.lines.find(l =>
          [l.name, ...(l.aliases || [])].some(name => name.toLowerCase() === lower)) || results.lines[0];
        if (match) {
          await showLine(match.id, '', null, focusView);
          return;
        }
      } catch {}
    }
    if (focusView) fit(national);
    search(lineParam);
    return;
  }
  const spotParam = params.get('spot')?.trim();
  if (spotParam && typeof railSpotter !== 'undefined' && railSpotter.openFromParam(spotParam, serviceDate, focusView)) return;
  const queryParam = params.get('q')?.trim();
  if (queryParam) {
    if (focusView) fit(national);
    search(queryParam);
  }
}

async function start() {
  const info = await get('/api/info');
  const d = info.feed_version;
  document.querySelector('#snapshot').textContent =
    `${info.preview ? "阶段预览 · " : ""}${d.slice(0,4)}-${d.slice(4,6)}-${d.slice(6)} 快照 · ${info.numbers.toLocaleString()} 个车次号 · ${info.stops.toLocaleString()} 座车站`;
  if (info.raillive_target_date) {
    document.querySelector('#snapshot').append(
      ` · ${info.raillive_target_date} 计划始发 ${Number(info.raillive_target_departures).toLocaleString()} 趟`);
  }
  if (!mapboxgl.supported()) {
    el('p', '当前浏览器无法使用 WebGL，时刻表仍可搜索。', panel);
    return;
  }
  const [style,stationAtlas] = await Promise.all([get('./map/split-style.json'),stationSymbols.prepare()]);
  style.sources['rail-detail'] = {type: 'geojson', data: new URL('./map/rail-detail.geojson', document.baseURI).href};
  style.layers.push(
    {id: 'rail-detail-track', type: 'line', source: 'rail-detail', minzoom: 9,
      filter: ['==', '$type', 'LineString'], paint: {'line-color': '#ff3300', 'line-width': 1.75}},
    {id: 'rail-detail-name', type: 'symbol', source: 'rail-detail', minzoom: 11,
      filter: ['==', '$type', 'LineString'], layout: {'symbol-placement': 'line-center',
        'text-field': ['get', 'rail'], 'text-font': ['Noto Sans Regular'], 'text-size': 12, 'text-offset': [0, 0.9]},
      paint: {'text-color': '#ff3300', 'text-halo-color': '#fff', 'text-halo-width': 1}},
    {id: 'rail-detail-junction', type: 'circle', source: 'rail-detail', minzoom: 11,
      filter: ['==', '$type', 'Point'], paint: {'circle-color': '#aaa', 'circle-radius': 4,
        'circle-stroke-color': '#fff', 'circle-stroke-width': 1}},
    {id: 'rail-detail-label', type: 'symbol', source: 'rail-detail', minzoom: 11,
      filter: ['==', '$type', 'Point'], layout: {'text-field': ['get', 'name'], 'text-offset': [0.7, 0],
        'text-anchor': 'left', 'text-font': ['Noto Sans Regular'], 'text-size': 12},
      paint: {'text-color': '#696969', 'text-halo-color': '#fff', 'text-halo-width': 1}}
  );
  const railwayLayers = style.layers.filter(layer => layer['source-layer'] === 'rail' || layer.source === 'rail-detail');
  const railwayLabels = railwayLayers.filter(layer => layer.type === 'symbol').map(layer => layer.id);
  const railwayTracks = railwayLayers.filter(layer => layer.type === 'line').map(layer => layer.id);
  const siteRoot = new URL('.', document.baseURI).href;
  const localAsset = path => /^https?:\/\//i.test(path) ? path : siteRoot + path.replace(/^\//, '');
  style.sprite = localAsset(style.sprite);
  style.glyphs = localAsset(style.glyphs);
  for (const source of Object.values(style.sources)) {
    if (source.tiles) source.tiles=source.tiles.map(localAsset);
    if (typeof source.data === 'string') source.data=localAsset(source.data);
  }
  if (typeof themeControl !== 'undefined') themeControl.applyToStyle(style);
  const layers=style.layers, scenerySource=style.sources.scenery;
  if (baseMode==='blank') {
    style.layers=layers.filter(layer=>layer.source!=='scenery');
    delete style.sources.scenery;
  }
  map = new mapboxgl.Map({
    container: 'map', style, fadeDuration: 0, dragRotate: false,
    center: [105, 35], zoom: 3.8, minZoom: 2, maxZoom: 17,
    renderWorldCopies: false, attributionControl: false, transformRequest: alignSatelliteRequest,
    localIdeographFontFamily: 'Noto Sans CJK SC, sans-serif'
  });
  bindMiddleButtonCamera(map);
  new ResizeObserver(() => map.resize()).observe(map.getContainer());
  map.addControl(new mapboxgl.NavigationControl({showCompass: false}), 'top-right');
  map.addControl(gpsLocate.control, 'top-right');
  if (typeof railSpotter !== 'undefined') map.addControl(railSpotter.control, 'top-right');
  const syncTopRightClear = () => {
    let bottom = 68;
    for (const node of document.querySelectorAll('.basemap-control, .mapboxgl-ctrl-top-right')) {
      const rect = node.getBoundingClientRect();
      if (rect.height > 0) bottom = Math.max(bottom, Math.ceil(rect.bottom) + 10);
    }
    document.body.style.setProperty('--top-right-clear', bottom + 'px');
  };
  const topRightObserver = new ResizeObserver(syncTopRightClear);
  for (const node of document.querySelectorAll('.basemap-control, .mapboxgl-ctrl-top-right')) topRightObserver.observe(node);
  window.addEventListener('resize', syncTopRightClear);
  syncTopRightClear();
  map.addControl(new mapboxgl.ScaleControl({unit: 'metric'}));
  map.addControl(new mapboxgl.AttributionControl({
    customAttribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors · 底图与站线 <a href="https://cnrail.geogv.org/zhcn/">中国铁路地图 / CC BY-SA 4.0</a> · 时刻表 <a href="https://github.com/wensimehrp/chinese-railway-gtfs">中国铁路 GTFS / CC BY 4.0</a>'
  }));
  map.on('move',()=>{
    if (!liveTimeline.playing) {
      regionLive.tick(liveTimeline.time());
    }
  });
  map.on('zoomend',liveTimeline.refreshPausedMap);
  map.on('load', () => {
    document.body.dataset.mapReady = 'true';
    map.addSource('selected-route', {type: 'geojson', data: route});
    map.addLayer({id: 'trip-line', type: 'line', source: 'selected-route',
      filter: ['all', ['==', '$type', 'LineString'], ['==', 'estimated', false], ['!has', 'debugState']],
      paint: {'line-color': selectionColor, 'line-width': ['case',['has','railway'],6,4]}});
    map.addLayer({id: 'trip-estimate', type: 'line', source: 'selected-route',
      filter: ['all', ['==', '$type', 'LineString'], ['==', 'estimated', true], ['!has', 'debugState']],
      paint: {'line-color': selectionColor, 'line-width': 3, 'line-dasharray': [2, 2]}});
    if (routingDebug) {
      map.addLayer({id: 'trip-debug-osm', type: 'line', source: 'selected-route',
        filter: ['all', ['==', '$type', 'LineString'], ['in', 'debugState', 'double', 'single']],
        paint: {'line-color': ['case', ['==', ['get', 'debugState'], 'single'], '#f59e0b', '#06b6d4'], 'line-width': 4}});
      map.addLayer({id: 'trip-debug-fallback', type: 'line', source: 'selected-route',
        filter: ['all', ['==', '$type', 'LineString'], ['==', 'debugState', 'fallback']],
        paint: {'line-color': '#ff00cc', 'line-width': 5.5, 'line-dasharray': [2, 1.5]}});
    }
    map.addLayer({id: 'trip-stop', type: 'circle', source: 'selected-route',
      filter: ['==', '$type', 'Point'],
      paint: {'circle-color': selectionColor, 'circle-radius': 4, 'circle-stroke-color': '#fff', 'circle-stroke-width': 1}});
    addStopBadges();
    // The base station symbols own their positions even when a highlighted
    // route adds a stop number and a second label at the same location.
    for (const stationLayer of stationSymbols.baseLayers) {
      if (map.getLayer(stationLayer)) map.moveLayer(stationLayer);
    }
    map.addSource('selected-station',{type:'geojson',data:selectedStation || emptyStation});
    map.addLayer({id:'selected-station-ring',type:'symbol',source:'selected-station',layout:{}});
    stationSymbols.install(stationAtlas);
    map.addLayer({id:'selected-station-name',type:'symbol',source:'selected-station',layout:{
      'text-field':['get','name'],'text-font':['Open Sans Bold'],'text-size':16,
      'text-anchor':map.getLayoutProperty(stationSymbols.nameLayers[0],'text-anchor'),
      'text-offset':map.getLayoutProperty(stationSymbols.nameLayers[0],'text-offset'),
      'text-padding':5,'text-allow-overlap':true
    },paint:{'text-color':'#642f9d','text-halo-color':'#fff','text-halo-width':2}});
    setupBasemaps(layers,scenerySource);
    gpsLocate.install();
    if (typeof railSpotter !== 'undefined') railSpotter.install();
    if (typeof themeControl !== 'undefined') themeControl.applyToMap(map);
    refreshRoute();
    const params = new URLSearchParams(location.search);
    const view = params.get('view')?.split(',').map(Number);
    const hasExplicitView = view?.length===3 && view.every(Number.isFinite) && Math.abs(view[0])<=180 &&
        Math.abs(view[1])<=80 && view[2]>=2 && view[2]<=17;
    const hasDeepLink = hasSelectionParam(params);
    if (hasExplicitView) {
      map.jumpTo({center:toMapCoordinates(view),zoom:view[2]});
    } else if (!hasDeepLink && !selectedStation && !route.features.length) fit(national);
    if (params.get('basemap')==='openrailwaymap') {
      railButton.click();
      ormButton.click();
    }
    if (hasDeepLink) void openSelectionFromParams(params, !hasExplicitView);
    window.addEventListener('popstate', () => {
      const current = new URLSearchParams(location.search);
      if (hasSelectionParam(current)) void openSelectionFromParams(current, true);
      else clearMapSelection();
    });
    liveTimeline.refreshPausedMap();
  });
  let dragged = false;
  map.on('mousedown', () => { dragged = false; });
  map.on('touchstart', () => { dragged = false; });
  map.on('dragstart', () => { dragged = true; });
  map.on('click', event => {
    if (dragged || (event.originalEvent?.button ?? 0) !== 0) return;
    if (typeof railSpotter !== 'undefined' && railSpotter.handleMapClick(event)) return;
    const hitLayers = ['selected-station-ring', 'selected-station-name', ...[...stationSymbols.nameLayers].reverse(), 'trip-stop-name', 'trip-stop-number', 'trip-stop', ...[...stationSymbols.baseLayers].reverse()].filter(id => map.getLayer(id));
    if (!hitLayers.length) { clearMapSelection(); return; }
    const feature = map.queryRenderedFeatures(event.point, {layers: hitLayers})[0];
    if (!feature) {
      if (map.getLayer('selected-train-heading') && map.queryRenderedFeatures(event.point,
          {layers:['selected-train-heading','selected-train-caption']}).length) {
        setPanelWindow('info');
        liveTimeline.trainCamera?.selectOnMap();
        return;
      }
      if (regionLive.selectPoint(event)) return;
      // Only a direct hit selects a railway. Empty pixels beside it dismiss the panel.
      const nameOf = item => item.properties.rail || item.properties['name:zh'];
      const detail = map.queryRenderedFeatures(event.point, {layers: ['rail-detail-track', 'rail-detail-junction']})[0];
      if (detail?.geometry.type === 'Point' && detail.properties.kid) {
        showStation(detail.properties.kid);
        return;
      }
      const railway = detail || map.queryRenderedFeatures(event.point, {layers: railwayLabels}).find(nameOf)
        || map.queryRenderedFeatures(event.point, {layers: railwayTracks}).find(nameOf);
      if (railway && nameOf(railway)) showLine(nameOf(railway), 'map');
      else clearMapSelection();
      return;
    }
    if (feature.source === 'selected-station') {
      setPanelWindow('info');
      return;
    }
    if (feature.source === 'selected-route') {
      if (feature.properties.id) showStation(feature.properties.id);
      else {
        clearMapSelection();
        new mapboxgl.Popup().setLngLat(feature.geometry.coordinates)
        .setText(`${feature.properties.number} · ${feature.properties.name}`).addTo(map);
      }
      return;
    }
    const name = feature.properties['name:zh'] || feature.properties.name;
    if (name && feature.geometry.type === 'Point') {
      if (feature.properties.kid) showStation(feature.properties.kid);
      else {
        clearMapSelection();
        search(name.replace(/站$/, ''), feature.geometry.coordinates);
      }
    } else clearMapSelection();
  });
}

start().catch(error => {
  el('p', `本地服务读取失败（${error.message}）`, panel);
  setPanelWindow('info');
});
