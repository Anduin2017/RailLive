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
const shareQueryKeys = ['train', 'trip', 'date', 'station', 'line', 'q', 'spot', 'diagram', 'from', 'to'];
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
  return ['trip', 'train', 'station', 'line', 'q', 'spot'].some(key => params.get(key)?.trim())
    || Boolean(params.get('from')?.trim() && params.get('to')?.trim());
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

// Selected train caption stays anchored directly above the carriage even in busy hubs.
const liveTrainLabelPlacement = {
  'text-anchor': 'bottom', 'text-offset': [0, -0.85],
  'text-allow-overlap': true, 'text-ignore-placement': true
};

// Regional live train labels prefer above-carriage placement ('bottom'), automatically dodge
// to top/sides when adjacent trains pass closely, and yield cleanly instead of colliding into text soup.
const regionTrainLabelPlacement = {
  'text-variable-anchor': ['bottom', 'top', 'left', 'right'],
  'text-radial-offset': 0.85,
  'text-justify': 'auto',
  'text-allow-overlap': false,
  'text-ignore-placement': false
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
  if (typeof theaterMode !== 'undefined') theaterMode.bindControls();
  if (typeof constructionRail !== 'undefined') constructionRail.bindControls();
}

setupMapSettings();
if (typeof quickAccess !== 'undefined') quickAccess.install();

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
    if (typeof quickAccess !== 'undefined') quickAccess.renderStrip();
    if (typeof stationPairPicker !== 'undefined') stationPairPicker.setSearchMode('single', true);
    else query.focus({preventScroll: true});
  }
};

function fit(bounds, maxZoom = 8) {
  if (map) map.fitBounds(bounds, {padding: mapPadding(), maxZoom, duration: 450});
}

function section(text, shareable = false, entity = null) {
  panel.replaceChildren();
  if (!shareable) {
    syncShareState(null);
    el('h2', text, panel);
    return;
  }
  const heading = el('div', null, panel, 'panel-heading');
  el('h2', text, heading);
  const actions = el('div', null, heading, 'panel-heading-actions');
  if (entity && typeof quickAccess !== 'undefined') {
    quickAccess.recordRecent(entity);
    const favBtn = quickAccess.createFavoriteButton(entity);
    if (favBtn) actions.append(favBtn);
  }
  const share = action(actions, '分享', async () => {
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
  if (typeof stationPair !== 'undefined' && stationPair.active) stationPair.clear();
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

function search(term, stationPosition) {
  term = term.trim();
  if (!term) return;
  clearMapSelection();
  query.value = term;
  query.blur();
  if (!stationPosition && typeof stationPair !== 'undefined') {
    const pair = stationPair.parseQuery(term);
    if (pair) {
      const version = ++panelVersion;
      setPanelWindow('search');
      panel.replaceChildren(loadingIndicator());
      void stationPair.openByNames(pair.fromRaw, pair.toRaw, {
        explicit: pair.explicit,
        arrow: pair.arrow
      }).then(handled => {
        if (!handled && version === panelVersion) runStandardSearch(term, stationPosition);
      });
      return;
    }
  }
  runStandardSearch(term, stationPosition);
}

function runStandardSearch(term, stationPosition) {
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
  if (typeof stationPairPicker !== 'undefined') stationPairPicker.cancelPicking(false);
  if (typeof constructionRail !== 'undefined') constructionRail.closePopup();
  if (resetShare) syncShareState(null);
  setPanelWindow('closed');
  const pairActive = typeof stationPair !== 'undefined' && stationPair.active;
  if (!panel.hasChildNodes() && !selectedStation && !route.features.length && !pairActive) return;
  map?.stop();
  ++panelVersion;
  panel.replaceChildren();
  liveTimeline.detachTrip();
  if (typeof stationIsochrone !== 'undefined' && stationIsochrone.active) stationIsochrone.close();
  if (pairActive) stationPair.clear();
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
  const fromParam = params.get('from')?.trim();
  const toParam = params.get('to')?.trim();
  if (fromParam && toParam && typeof stationPair !== 'undefined') {
    await stationPair.openByNames(fromParam, toParam, {
      dateStr: serviceDate,
      explicit: true,
      arrow: true,
      focusView
    });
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
    if (typeof constructionRail !== 'undefined') constructionRail.install();
    gpsLocate.install();
    if (typeof railSpotter !== 'undefined') railSpotter.install();
    if (typeof stationPairPicker !== 'undefined') stationPairPicker.install();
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
    if (typeof stationPairPicker !== 'undefined' && stationPairPicker.handleMapClick(event)) return;
    if (typeof stationIsochrone !== 'undefined' && stationIsochrone.handleMapClick(event)) return;
    if (typeof stationPair !== 'undefined' && stationPair.handleMapClick(event)) return;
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
      if (typeof constructionRail !== 'undefined' && constructionRail.handleMapClick(event, true)) return;
      const railway = detail || map.queryRenderedFeatures(event.point, {layers: railwayLabels}).find(nameOf)
        || map.queryRenderedFeatures(event.point, {layers: railwayTracks}).find(nameOf);
      if (railway && nameOf(railway)) showLine(nameOf(railway), 'map');
      else if (typeof constructionRail !== 'undefined' && constructionRail.handleMapClick(event)) return;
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
