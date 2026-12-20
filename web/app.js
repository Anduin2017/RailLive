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
const coordinateFit = {
  // Linear calibration from inverted-GCJ-02 to CNRail's shifted/scaled vector-tile grid,
  // fitted against 2,877 shared stations (GTFS is pure WGS-84; CNRail applies inverse GCJ-02 + linear fit).
  xx: 1.016121734, xy: -0.000001181, x0: -5.130512189,
  yx: 0.000002243, yy: 1.012303160, y0: 1.104685380
};
let panelVersion = 0;
const defaultPageTitle = document.title;
const pageBrandSuffix = ' · 中国铁路实况';
const shareQueryKeys = ['train', 'trip', 'date', 'station', 'line', 'q'];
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
  return ['trip', 'train', 'station', 'line', 'q'].some(key => params.get(key)?.trim());
}

function syncShareState(selection = null, title = defaultPageTitle) {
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

function runLabel(run, seconds) {
  return trainLabel(run.number,run.arrivals.find(([arrival])=>arrival>seconds)?.[1],run.destination);
}

const trainClasses = {
  G: ['高速动车（高G）', '#bf2949'],
  T: ['高速特快（高T）', '#d9531e'],
  K: ['高速快速（高K）', '#1d70b8'],
  D: ['动车 / 动集', '#2e5090'],
  C: ['城际', '#008476'],
  S: ['市郊', '#59801d'],
  Z: ['普速 160 km/h 级', '#513580'],
  N: ['普速 140 km/h 级', '#a05b13'],
  V: ['普速 120 km/h 级', '#765142'],
  Y: ['旅游', '#a53684']
};
const selectedTrainScale = 1.5;
const ordinaryTrainColor = '#536170';

function trainClassStyle(sprite=false) {
  const value=color=>sprite ? trainBodyIcon(color) : color;
  const expression=['match',['get','prefix']];
  for (const [prefix,[,color]] of Object.entries(trainClasses)) expression.push(prefix,value(color));
  expression.push(value(ordinaryTrainColor));
  return expression;
}

function trainBodyIcon(color) {
  const id='train-body-'+color.slice(1);
  if (map.hasImage(id)) return id;
  const canvas=document.createElement('canvas');
  const ratio=3, width=14, length=11;
  canvas.width=width*ratio;
  canvas.height=length*ratio;
  const ctx=canvas.getContext('2d');
  ctx.scale(ratio,ratio);
  ctx.beginPath();
  ctx.roundRect(0.5,0.5,width-1,length-1,2);
  ctx.fillStyle=color;
  ctx.fill();
  ctx.strokeStyle='white';
  ctx.lineWidth=1;
  ctx.stroke();
  // The sprite points north. Map rotation aligns the tips with the train's path.
  ctx.beginPath();
  ctx.moveTo(3,7.5);
  ctx.lineTo(width/2,3.2);
  ctx.lineTo(width-3,7.5);
  ctx.lineWidth=1.4;
  ctx.lineJoin='round';
  ctx.stroke();
  map.addImage(id,ctx.getImageData(0,0,canvas.width,canvas.height),{pixelRatio:ratio});
  return id;
}

function indexedTrackPoint(path,at) {
  let i=0,j=path.length-1;
  while (i+1<j) {
    const mid=(i+j)>>>1;
    if (path[mid][0]<=at) i=mid; else j=mid;
  }
  const [a,x,y]=path[i],[b,u,v]=path[j];
  const f=Math.max(0,Math.min(1,(at-a)/(b-a||1)));
  return {coord:toMapCoordinates([x+(u-x)*f,y+(v-y)*f]),i};
}

function extendedTrackPoint(path,at) {
  if (path.length>=2 && at<path[0][0]) {
    const [a,x,y]=path[0],[b,u,v]=path[1];
    const f=(at-a)/(b-a||1);
    return toMapCoordinates([x+(u-x)*f,y+(v-y)*f]);
  }
  if (path.length>=2 && at>path[path.length-1][0]) {
    const [a,x,y]=path[path.length-2],[b,u,v]=path[path.length-1];
    const f=(at-a)/(b-a||1);
    return toMapCoordinates([x+(u-x)*f,y+(v-y)*f]);
  }
  return indexedTrackPoint(path,at).coord;
}

// Both the area map and the selected run sample the same offline display leg.
function displayMotion(leg,t) {
  const duration=leg.end-leg.start, elapsed=t-leg.start;
  if (elapsed<0 || elapsed>=duration) return null;
  const ramp=Math.min(60,duration/4), left=duration-elapsed;
  const length=leg.length ?? leg.path.at(-1)[0], cruise=length/(duration-ramp);
  const at=elapsed<ramp ? cruise*elapsed*elapsed/(2*ramp)
    : left<ramp ? length-cruise*left*left/(2*ramp) : cruise*(elapsed-ramp/2);
  return {at,speed:3.6*cruise*Math.min(1,elapsed/ramp,left/ramp),display:leg,
    coord:s=>extendedTrackPoint(leg.path,s)};
}

function trainViewport() {
  const box=map.getBounds(), canvas=map.getCanvas();
  const west=box.getWest(), east=box.getEast(), south=box.getSouth(), north=box.getNorth();
  // Keep tails, labels and trains approaching the edge inside the draw buffer.
  const dx=(east-west)*96/Math.max(1,canvas.clientWidth);
  const dy=(north-south)*96/Math.max(1,canvas.clientHeight);
  return ([x,y])=>x>=west-dx && x<=east+dx && y>=south-dy && y<=north+dy;
}

// Align the first metres of a departure with a nearby single-line station icon.
// Skip multi-yard hubs (>28 m offset) so trains never slide sideways across platforms.
function platformExit(pointAt,start,station,at) {
  if (!station || at-start>5000) return pointAt;
  const p=pointAt(start), dx=station[0]-p[0], dy=station[1]-p[1];
  const offsetM=111200*Math.hypot(dx*Math.cos(p[1]*Math.PI/180),dy);
  if (offsetM>28 || offsetM<0.5) return pointAt;
  const blend=Math.max(180,offsetM*6);
  if (at-start>blend+1500) return pointAt;
  return s=>{
    const q=pointAt(s);
    const u=Math.max(0,Math.min(1,(s-start)/blend));
    const f=1-u*u*(3-2*u);
    return [q[0]+f*dx,q[1]+f*dy];
  };
}

// China Railway left-hand running: offset single-centerline trajectories 2.5 m left
// (half of 5.0 m HSR double-track spacing) using a 120 m symmetric chord to keep
// corners smooth. Automatically skipped once Phase 2 supplies directed OSM tracks.
const railLeftOffsetMeters=2.5;
const stationFadeSeconds=12;
const physicalTrainLengthMeters=210;

function usesSyntheticLeftOffset(meta) {
  if (!meta) return true;
  return !(meta.directedTrack || meta.osmRouted || meta.trackAligned);
}

function leftTrackCurve(pointAt,metaOrOffset=true) {
  const offset=typeof metaOrOffset==='number' ? metaOrOffset
    : usesSyntheticLeftOffset(typeof metaOrOffset==='object' ? metaOrOffset : null) && metaOrOffset ? railLeftOffsetMeters : 0;
  if (!offset) return pointAt;
  const halfWindow=60;
  return s=>{
    const p=pointAt(s);
    let a=pointAt(s+halfWindow), b=pointAt(s-halfWindow);
    const cosLat=Math.max(0.15,Math.cos(p[1]*Math.PI/180));
    let tx=(a[0]-b[0])*cosLat, ty=a[1]-b[1];
    let len=Math.hypot(tx,ty);
    if (len<1e-10) {
      a=pointAt(s+15); b=pointAt(s-15);
      tx=(a[0]-b[0])*cosLat; ty=a[1]-b[1];
      len=Math.hypot(tx,ty);
    }
    if (len<1e-10) return p;
    const nx=-ty/len, ny=tx/len;
    return [p[0]+(nx*offset)/(111320*cosLat), p[1]+(ny*offset)/111320];
  };
}

function trackBearingAt(pointAt,s,span=30) {
  const p=pointAt(s), a=pointAt(s+span), b=pointAt(s-span);
  const dx=(a[0]-b[0])*Math.cos(p[1]*Math.PI/180), dy=a[1]-b[1];
  if (dx===0 && dy===0) return null;
  return Math.atan2(dx,dy)*180/Math.PI;
}

function stationFadeOpacity(t,departedAt,arrivingAt) {
  const ease=u=>u*u*(3-2*u);
  let opacity=1;
  if (Number.isFinite(departedAt)) {
    const since=t-departedAt;
    if (since>=0 && since<stationFadeSeconds) {
      opacity=Math.min(opacity,0.08+0.92*ease(since/stationFadeSeconds));
    }
  }
  if (Number.isFinite(arrivingAt)) {
    const until=arrivingAt-t;
    if (until>=0 && until<stationFadeSeconds) {
      opacity=Math.min(opacity,0.08+0.92*ease(until/stationFadeSeconds));
    }
  }
  return opacity;
}

function visibleTailStart(run, seconds) {
  // Keep full train length visible on departure; smooth opacity handles station entry/exit.
  return -Infinity;
}

function trainCarriages(head,at,pointAt,first=-Infinity,scale=1) {
  const parts=[head];
  const latitude=head.geometry.coordinates[1];
  // Base 5-car 56 px consist at wide zooms; at high zoom (z>=14) grow smoothly to
  // real ~210 m 8-car EMU length with every carriage independently sampled on the curve.
  const metresPerPx=40030228*Math.cos(latitude*Math.PI/180)/(512*2**map.getZoom()*1.014);
  const desiredPx=Math.max(56*scale,Math.min(260*scale,physicalTrainLengthMeters/metresPerPx));
  const stepPx=(desiredPx>60*scale ? 10.6 : 11.25)*scale;
  const cars=Math.max(5,Math.min(24,Math.round(desiredPx/stepPx)));
  const pitch=stepPx*metresPerPx;
  const tangentSpan=Math.max(12,pitch*0.45);
  const {id,day,state,parked,prefix,opacity}=head.properties;
  for (let car=1;car<cars;car++) {
    const s=at-car*pitch;
    if (s<first) break;
    const coord=pointAt(s);
    const bearing=trackBearingAt(pointAt,s,tangentSpan) ?? head.properties.bearing;
    parts.push({type:'Feature',geometry:{type:'Point',coordinates:coord},
      properties:{car,id,day,state,parked,bearing,prefix,opacity:opacity ?? 1}});
  }
  return parts;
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

const sheetHandle = document.querySelector('#sheet-handle');
let sheetDrag, sheetMotion, sheetFrame;

function resetSheet(expanded) {
  cancelAnimationFrame(sheetFrame);
  sheetMotion = sheetDrag = null;
  delete sidebar.dataset.moving;
  sidebar.style.removeProperty('--sheet-y');
  sidebar.style.removeProperty('--sheet-clip');
  sidebar.dataset.expanded = String(expanded);
  sheetHandle.setAttribute('aria-expanded', String(expanded));
  sheetHandle.setAttribute('aria-label', expanded ? '收回到半屏' : '展开信息卡');
}

function startSheetMotion() {
  cancelAnimationFrame(sheetFrame);
  if (sheetMotion) return;
  const rect = sidebar.getBoundingClientRect();
  const expanded = sidebar.dataset.expanded === 'true';
  // Measure the actual middle stop with the current viewport and timeline.
  if (expanded) sidebar.dataset.expanded = 'false';
  const half = expanded ? sidebar.getBoundingClientRect() : rect;
  if (expanded) sidebar.dataset.expanded = 'true';
  sheetMotion = {
    y:rect.top, rest:half.top, bottomGap:innerHeight - half.bottom,
    sideGap:half.left, height:innerHeight, expanded
  };
}

function placeSheet(y) {
  const motion = sheetMotion;
  motion.y = Math.max(0, Math.min(motion.height, y));
  const fraction = motion.rest ? Math.min(1, motion.y / motion.rest) : 0;
  const bottom = Math.max(0, motion.y + motion.bottomGap * fraction - Math.max(0,motion.y-motion.rest));
  sidebar.style.setProperty('--sheet-y', motion.y + 'px');
  sidebar.style.setProperty('--sheet-clip', 'inset(0 ' + motion.sideGap*fraction + 'px ' + bottom + 'px round ' + 12*fraction + 'px)');
  sidebar.dataset.moving = 'true';
}

function settleSheet(target, velocity = 0) {
  const motion = sheetMotion;
  const end = target === 'closed' ? motion.height : target === 'full' ? 0 : motion.rest;
  const start = motion.y, distance = start - end;
  motion.target = target;
  function finish() {
    if (target === 'closed') closeInfoPanel();
    else resetSheet(target === 'full');
  }
  if (matchMedia('(prefers-reduced-motion: reduce)').matches || Math.abs(distance)<0.5) {
    finish();
    return;
  }
  // Critically damped spring, evaluated from elapsed time in seconds.
  const started = performance.now(), damping = 22;
  const initialSpeed = Math.max(-1800,Math.min(1800,velocity));
  function frame(time) {
    const t = Math.max(0,(time-started)/1000);
    const offset = (distance + (initialSpeed + damping*distance)*t)*Math.exp(-damping*t);
    if (Math.abs(offset)<0.5 || t>0.55) return finish();
    placeSheet(end+offset);
    sheetFrame = requestAnimationFrame(frame);
  }
  sheetFrame = requestAnimationFrame(frame);
}

function resistedTravel(distance, threshold) {
  const travel = Math.max(0, distance - 6);
  const ramp = Math.min(12, Math.max(0, distance - threshold));
  // Blend the slope from 1/3 to 1 over 12px without jumping in position.
  return travel / 3 + ramp*ramp/36 + (2/3)*Math.max(0,distance-threshold-12);
}

sheetHandle.onpointerdown = event => {
  if (!event.isPrimary || event.button !== 0) return;
  startSheetMotion();
  sheetHandle.setPointerCapture(event.pointerId);
  sheetDrag = {id:event.pointerId, finger:event.clientY, start:sheetMotion.y,
    threshold:Math.max(44,Math.min(72,innerHeight*.08)), at:event.timeStamp, velocity:0};
};
function trackSheet(event) {
  const drag = sheetDrag;
  const delta = event.clientY - drag.finger;
  let y = drag.start + Math.sign(delta)*resistedTravel(Math.abs(delta),drag.threshold);
  drag.pastMiddle = 0;
  if (drag.start < sheetMotion.rest && y > sheetMotion.rest) {
    drag.pastMiddle = y - sheetMotion.rest;
    y = sheetMotion.rest + resistedTravel(drag.pastMiddle,drag.threshold);
  }
  const previous = sheetMotion.y;
  if (y !== previous && (Math.abs(delta)>6 || sidebar.dataset.moving)) placeSheet(y);
  const elapsed = event.timeStamp-drag.at;
  if (elapsed>0) drag.velocity = elapsed>100 ? 0 : .4*drag.velocity + .6*(sheetMotion.y-previous)*1000/elapsed;
  drag.at = event.timeStamp;
  return delta;
}
sheetHandle.onpointermove = event => {
  if (sheetDrag?.id === event.pointerId) trackSheet(event);
};
function releaseSheet(event, cancelled) {
  if (sheetDrag?.id !== event.pointerId) return;
  const drag = sheetDrag, motion = sheetMotion;
  const delta = cancelled ? 0 : trackSheet(event);
  let target = motion.target || (motion.expanded ? 'full' : 'half');
  if (delta >= drag.threshold) {
    target = 'half';
    // When dragging from the top, reserve a deliberate second stretch below
    // the middle stop. Keep it reachable even on a short screen.
    const available = Math.max(0,motion.height - drag.finger - (motion.rest-drag.start) - drag.threshold);
    const secondGate = Math.min(available*.8,Math.max(drag.threshold,available*.6));
    if (drag.start >= motion.rest || drag.pastMiddle > secondGate) target = 'closed';
  }
  if (delta <= -drag.threshold) target = 'full';
  sheetDrag = null;
  settleSheet(target,drag.velocity);
}
sheetHandle.onpointerup = event => releaseSheet(event,false);
sheetHandle.onlostpointercapture = event => releaseSheet(event,true);
sheetHandle.onclick = event => {
  if (event.detail || sheetDrag) return;
  startSheetMotion();
  settleSheet(sidebar.dataset.expanded === 'true' ? 'half' : 'full');
};
window.addEventListener('resize', () => {
  if (sheetMotion) resetSheet(sheetMotion.expanded);
});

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

function inGcj02Bounds(lon, lat) {
  return lon >= 72.004 && lon <= 137.8347 && lat >= 0.8293 && lat <= 55.8271;
}

function wgs84ToGcj02([lon, lat]) {
  if (!inGcj02Bounds(lon, lat)) return [lon, lat];
  const a = 6378245.0, ee = 0.00669342162296594323;
  const x = lon - 105.0, y = lat - 35.0;
  let dlat = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * Math.sqrt(Math.abs(x));
  dlat += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
  dlat += (20.0 * Math.sin(y * Math.PI) + 40.0 * Math.sin(y / 3.0 * Math.PI)) * 2.0 / 3.0;
  dlat += (160.0 * Math.sin(y / 12.0 * Math.PI) + 320.0 * Math.sin(y * Math.PI / 30.0)) * 2.0 / 3.0;
  let dlon = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * Math.sqrt(Math.abs(x));
  dlon += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
  dlon += (20.0 * Math.sin(x * Math.PI) + 40.0 * Math.sin(x / 3.0 * Math.PI)) * 2.0 / 3.0;
  dlon += (150.0 * Math.sin(x / 12.0 * Math.PI) + 300.0 * Math.sin(x / 30.0 * Math.PI)) * 2.0 / 3.0;
  const radlat = lat * Math.PI / 180.0;
  const magic = 1.0 - ee * Math.sin(radlat) ** 2;
  const sqrtm = Math.sqrt(magic);
  dlat = (dlat * 180.0) / ((a * (1.0 - ee)) / (magic * sqrtm) * Math.PI);
  dlon = (dlon * 180.0) / (a / sqrtm * Math.cos(radlat) * Math.PI);
  return [lon + dlon, lat + dlat];
}

function gcj02ToWgs84([lon, lat]) {
  if (!inGcj02Bounds(lon, lat)) return [lon, lat];
  let wl = lon, wb = lat;
  for (let i = 0; i < 4; i++) {
    const [gl, gb] = wgs84ToGcj02([wl, wb]);
    wl += lon - gl;
    wb += lat - gb;
  }
  return [wl, wb];
}

function wgs84ToMap([lon, lat]) {
  const {xx, xy, x0, yx, yy, y0} = coordinateFit;
  return [xx * lon + xy * lat + x0, yx * lon + yy * lat + y0];
}

function mapToWgs84(lon, lat) {
  const {xx, xy, x0, yx, yy, y0} = coordinateFit;
  const determinant = xx * yy - xy * yx;
  return [(yy * (lon - x0) - xy * (lat - y0)) / determinant,
          (xx * (lat - y0) - yx * (lon - x0)) / determinant];
}

function toMapCoordinates(coord) {
  // GTFS, OpenRailwayMap, and EOX Satellite are WGS-84; CNRail tiles sit on a linearly shifted/scaled inverted-GCJ-02 grid.
  return wgs84ToMap(gcj02ToWgs84(coord));
}

function fromMapCoordinates(lon, lat) {
  return wgs84ToGcj02(mapToWgs84(lon, lat));
}

const eoxService = 'https://tiles.maps.eox.at/wms?';
const eoxTiles = eoxService + 'SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap&LAYERS=s2cloudless_3857'
  + '&STYLES=&SRS=EPSG:3857&FORMAT=image/jpeg&WIDTH=256&HEIGHT=256&BBOX={bbox-epsg-3857}';
const mercatorRadius = 6378137;
const radians = Math.PI / 180;

function alignSatelliteRequest(url) {
  if (!url.startsWith(eoxService)) return {url};
  const request = new URL(url);
  const bbox = request.searchParams.get('BBOX')?.split(',').map(Number);
  if (!bbox || bbox.length !== 4 || !bbox.every(Number.isFinite)) return {url};
  function reproject(x, y) {
    const [lon, lat] = fromMapCoordinates(x / mercatorRadius / radians,
      Math.atan(Math.sinh(y / mercatorRadius)) / radians);
    return [mercatorRadius * lon * radians,
      mercatorRadius * Math.asinh(Math.tan(lat * radians))];
  }
  const [west, south, east, north] = bbox;
  request.searchParams.set('BBOX', [...reproject(west, south), ...reproject(east, north)]
    .map(value => value.toFixed(2)).join(','));
  return {url: request.href};
}

const blankPreference='rails.blankBasemap';
let baseMode='map';
try { if (localStorage.getItem(blankPreference)==='true') baseMode='blank'; } catch {}
const railButton = document.querySelector('#rail-basemap');
const satelliteButton = document.querySelector('#satellite-basemap');
const fastButton = document.querySelector('#fast-basemap');
const ormButton = document.querySelector('#orm-basemap');
const blankButton = document.querySelector('#blank-basemap');

function setupBasemaps(layers, scenerySource) {
  const status = document.querySelector('#basemap-status');
  const satelliteId = 'eox-sentinel-satellite';
  const scenery = layers.filter(layer=>layer.source==='scenery');
  const railOptions = document.querySelector('#rail-basemap-options');
  const credit = document.querySelector('#orm-credit');
  const replacedTracks = layers.filter(layer => layer.source === 'rail-detail' ||
    ['rail','platform','subway','railcluster'].includes(layer['source-layer']));
  const previousVisibility = new Map();
  let stopOverlay;
  let ormLimited = false;
  let loadingTimer, fallbackMode;
  let showingImagery = false;

  function syncButtons() {
    const railwaySelected = baseMode==='map' || baseMode==='orm';
    railButton.setAttribute('aria-pressed',railwaySelected);
    railOptions.hidden = !railwaySelected;
    for (const [mode,button] of [['map',fastButton],['satellite',satelliteButton],['blank',blankButton],['orm',ormButton]])
      button.setAttribute('aria-pressed',mode===baseMode);
  }

  function showScenery(mode) {
    if (mode==='blank') {
      if (map.getSource('scenery')) {
        for (const layer of scenery) map.removeLayer(layer.id);
        map.removeSource('scenery');
      }
      return;
    }
    if (!map.getSource('scenery')) {
      map.addSource('scenery',scenerySource);
      // Restore the original stacking order beneath the railway overlays.
      let before='rail-detail-track';
      for (const layer of [...layers].reverse()) {
        if (layer.source==='rail-detail' || ['railpoi0','railpoi1'].includes(layer['source-layer'])) continue;
        if (layer.source==='scenery') map.addLayer(layer,before);
        before=layer.id;
      }
    }
    for (const layer of scenery) {
      const hide=mode==='satellite' && ['fill','line'].includes(layer.type);
      const visibility=hide ? 'none' : (layer.layout?.visibility ?? 'visible');
      if ((map.getLayoutProperty(layer.id,'visibility') ?? 'visible')!==visibility)
        map.setLayoutProperty(layer.id,'visibility',visibility);
    }
  }

  function setStatus(message) {
    status.textContent = message;
    status.hidden = !message;
  }

  function showOffline(mode, message='') {
    if (stopOverlay) {
      stopOverlay();
      stopOverlay = null;
      credit.hidden = true;
      for (const [id,visibility] of previousVisibility) map.setLayoutProperty(id,'visibility',visibility);
      previousVisibility.clear();
    }
    baseMode=mode;
    try { localStorage.setItem(blankPreference,String(mode==='blank')); } catch {}
    clearTimeout(loadingTimer);
    showingImagery = false;
    if (map.getLayer(satelliteId)) map.removeLayer(satelliteId);
    if (map.getSource(satelliteId)) map.removeSource(satelliteId);
    showScenery(mode);
    syncButtons();
    setStatus(message);
  }

  function showSatellite() {
    if (baseMode==='satellite') return;
    if (!navigator.onLine) {
      setStatus('卫星影像需要联网。');
      return;
    }
    if (baseMode==='orm') showOffline(fallbackMode);
    fallbackMode=baseMode;
    baseMode='satellite';
    syncButtons();
    setStatus('正在加载卫星影像…');
    map.addSource(satelliteId, {
      type: 'raster', tiles: [eoxTiles], tileSize: 256, minzoom: 2, maxzoom: 13,
      bounds: [30, 0, 150, 65],
      attribution: '<a href="https://cloudless.eox.at/" target="_blank" rel="noopener">EOxCloudless</a> by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2016) · <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener">CC BY 4.0</a>'
    });
    map.addLayer({id: satelliteId, type: 'raster', source: satelliteId,
      paint: {'raster-fade-duration': 0}}, layers.find(layer=>layer.type!=='background' && map.getLayer(layer.id)).id);
    loadingTimer = setTimeout(() => showOffline(fallbackMode,'卫星影像未加载，已恢复原底图。'), 12000);
  }

  function showOpenRailwayMap() {
    if (baseMode!=='map') return;
    if (ormLimited) { setStatus('OpenRailwayMap 已限流，请稍后再试。'); return; }
    if (!navigator.onLine) { setStatus('OpenRailwayMap 需要联网。'); return; }
    fallbackMode='map';
    baseMode='orm';
    syncButtons();
    showScenery('map');
    credit.hidden=false;
    setStatus('正在加载 OpenRailwayMap…');
    const ready=() => {
      if (baseMode!=='orm' || previousVisibility.size) return;
      clearTimeout(loadingTimer);
      for (const {id} of replacedTracks) {
        if (!map.getLayer(id)) continue;
        previousVisibility.set(id,map.getLayoutProperty(id,'visibility') || 'visible');
        map.setLayoutProperty(id,'visibility','none');
      }
      setStatus('');
    };
    const fail=limited => {
      ormLimited = limited === true;
      showOffline(fallbackMode,(ormLimited ? 'OpenRailwayMap 已限流。' : 'OpenRailwayMap 暂不可用。')+'已恢复原底图。');
    };
    loadingTimer=setTimeout(fail,12000);
    stopOverlay=openRailwayOverlay(map,'rail-detail-track',ready,fail);
  }

  map.on('sourcedata', event => {
    if (baseMode!=='satellite' || showingImagery || event.sourceId !== satelliteId || event.tile?.state !== 'loaded') return;
    clearTimeout(loadingTimer);
    showingImagery = true;
    showScenery('satellite');
    setStatus('');
  });
  map.on('error', event => {
    if (event.sourceId === satelliteId) {
      const source=map.getSource(satelliteId);
      if (baseMode==='satellite') queueMicrotask(() => {
        if (baseMode==='satellite' && map.getSource(satelliteId)===source)
          showOffline(fallbackMode,'卫星影像暂不可用，已恢复原底图。');
      });
    } else if (event.sourceId?.startsWith('orm-')) {
      const source=map.getSource(event.sourceId);
      queueMicrotask(() => {
        if (baseMode==='orm' && source && source===map.getSource(event.sourceId))
          showOffline(fallbackMode,'铁路图层加载失败，已恢复原底图。');
      });
    } else {
      console.error(event.error);
    }
  });
  window.addEventListener('offline', () => {
    if (baseMode==='satellite' || baseMode==='orm') showOffline(fallbackMode,'网络已断开，已恢复原底图。');
  });
  railButton.onclick = () => {
    if (baseMode!=='map' && baseMode!=='orm') showOffline('map');
  };
  fastButton.onclick = () => showOffline('map');
  satelliteButton.onclick = showSatellite;
  ormButton.onclick = showOpenRailwayMap;
  blankButton.onclick = () => showOffline('blank');
  railButton.disabled = satelliteButton.disabled = fastButton.disabled = ormButton.disabled = blankButton.disabled = false;
  showOffline(baseMode);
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
        if (span) addLine(trip.geometry.slice(span[0],span[1]+1).map(toMapCoordinates),true);
      } else if (trip.matchedPath) {
        const {path,stops:matched}=trip.matchedPath;
        const a=matched[seq].at,b=matched[seq+1].at;
        if (a!==null && b!==null && b>a) addLine(path.between(a,b).map(toMapCoordinates),false);
      }
    }
  } else if (trip.matchedPath?.stops[0].at!=null && trip.matchedPath.stops.at(-1).at!=null) {
    const {path,stops:matched}=trip.matchedPath;
    addLine(path.between(matched[0].at,matched.at(-1).at).map(toMapCoordinates),false);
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
      syncShareState({line: shareKey}, `${line.name}${pageBrandSuffix}`);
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
    for (const section of line.sections || []) {
      action(panel, section.label, () => showLine(section.id), 'station-filter');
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

function stationOverview(station, body) {
  const facts = el('dl', null, body, 'station-facts');
  const bureaus = [...new Set(station.lines.map(line => line.bureau).filter(Boolean))];
  const regions = [...new Set(station.lines.map(line => line.region).filter(Boolean))];
  for (const [label, value] of [
    ['电报码', station.teleCode],
    ['时刻表站点代码', station.hasTimetable && station.id !== station.teleCode ? station.id : null],
    ['同站时刻表编号', station.alternateCodes?.join('、')],
    ['运营', station.operators?.join('、') || bureaus.map(bureau => bureau === '香港' ? bureau : bureau + '局').join('、')],
    ['所在地区', station.location || regions.join('、')]
  ]) {
    if (!value) continue;
    const item = el('div', null, facts);
    el('dt', label, item);
    el('dd', value, item);
  }
  if (station.coordinateQuality === 'interpolated') {
    el('p', station.mapPosition ? '时刻表坐标由邻站估算，地图已使用原站点位。' : '时刻表坐标由邻站估算，本站的准确点位待核实。', body, 'meta');
  }
  if (station.positionDifferenceKm) {
    el('p', `原站与时刻表的点位相距约 ${station.positionDifferenceKm} 公里，地图使用原站位置。`, body, 'meta');
  }
  el('h3', '接入线路', body);
  if (station.otherSourceLines?.length) {
    const extra = el('details', null, body);
    el('summary', '原站线路站序另有收录', extra);
    for (const edge of station.otherSourceLines) action(extra, edge.line, () => showLine(edge.eid));
  }
  if (station.gtfsDifferences?.length) {
    const extra = el('details', null, body, 'gtfs-connections');
    el('summary', '对照 GTFS 配套线路表（' + station.gtfsDifferences.length + ' 条差异）', extra);
    el('p', '以下记录使用 GTFS 配套站序；点击可查看该表的完整范围。', extra, 'meta');
    for (const row of station.gtfsDifferences) {
      const item = el('p', null, extra);
      action(item, row.line, () => showLine(row.line, 'gtfs'));
      el('small', ' ' + [row.previous,station.name,row.next].filter(Boolean).join(' → '), item);
    }
  }
  if (!station.lines.length) {
    el('p', station.sourceCard ? '原站站卡未列出接入线路。' : '未取得本站的接入线路资料。', body, 'meta');
    return;
  }
  if (!station.sourceCard) el('p', station.relationSource === 'line-sequence' ? '原站站卡未提供线路关系。以下线路的原站站序收录了本站，邻站按表中顺序显示。' : '原站站卡关系未收录，以下按 GTFS 配套线路表站序显示。', body, 'meta');
  for (const line of station.lines) {
    const card = el('article', null, body, 'station-line');
    const lineType = line.railType === 'LINK' ? '联络线' : line.railType || '类型未知';
    if (lineType === '高速铁路') card.classList.add('station-line-high-speed');
    if (lineType === '快速铁路') card.classList.add('station-line-fast');
    if (lineType === '普速铁路') card.classList.add('station-line-conventional');
    const heading = el('h4', null, card);
    const lineButton = action(heading, null, () => showLine(line.eid || line.line, line.source === 'gtfs' ? 'gtfs' : '', station), 'station-line-link');
    lineButton.setAttribute('aria-label', `查看${line.line}详情（${lineType}）`);
    if (/^#[0-9a-f]{6}$/i.test(line.color || '')) {
      const swatch = el('span', null, lineButton, 'source-line-swatch');
      swatch.style.backgroundColor = line.color;
      swatch.title = '中国铁路地图站卡配色';
    }
    el('span', line.line, lineButton, 'station-line-name');
    el('span', lineType, lineButton, 'station-line-type');
    el('span', '›', lineButton, 'station-line-arrow').setAttribute('aria-hidden', 'true');
    if (line.directions) {
      const neighbors = el('div', null, card, 'line-neighbors');
      for (const [side,label] of [['previous','前一站'], ['next','后一站']]) {
        for (const direction of line.directions[side]) {
          if (!direction.name && !direction.destination) continue;
          const item = el('div', null, neighbors);
          el('small', label, item);
          if (direction.id) action(item, direction.name, () => showStation(direction.id));
          else if (direction.name) el('span', direction.name, item);
          if (direction.destination) el('small', direction.destination + '方向', item);
        }
      }
      for (const [side,label] of [['previous','线路起点'], ['next','线路终点']]) {
        const entries = line.directions[side];
        if (entries.length && entries.every(entry => entry.status === 'END' && !entry.name)) {
          el('small', line.source === 'line-sequence' ? label.replace('线路', '站序') : label, card, 'line-endpoint');
        }
      }
      continue;
    }
    if (!line.previous && !line.next) {
      el('small', '线路表未列出相邻站', card, 'station-line-source');
      continue;
    }
    const neighbors = el('div', null, card, 'line-neighbors');
    for (const [label, name, id] of [
      ['前一站', line.previous, line.previousId],
      ['后一站', line.next, line.nextId]
    ]) {
      if (!name) continue;
      const item = el('div', null, neighbors);
      const caption = el('div', null, item, 'line-neighbor-caption');
      el('span', label, caption);
      if (!line.previous) el('span', '线路起点', caption, 'line-endpoint');
      if (!line.next) el('span', '线路终点', caption, 'line-endpoint');
      if (id) action(item, name, () => showStation(id));
      else el('div', name, item);
    }
  }
}

const stationCallLabels = {origin: '始发', through: '经停', terminal: '终到'};

function stationTrainList(trains, body, initialKind = 'all') {
  function orderTime(train) {
    const time = train.arrival || train.departure;
    return time ? showTime(time).slice(0, 5) : '99:99';
  }
  const rows = [...trains].sort((a, b) => orderTime(a).localeCompare(orderTime(b)));
  const filters = el('div', null, body, 'station-filters');
  filters.setAttribute('role', 'group');
  filters.setAttribute('aria-label', '本站到发类型');
  const choices = [['all', '全部'], ...Object.entries(stationCallLabels)];
  const filterButtons = choices.map(([kind, label]) => {
    const count = kind === 'all' ? rows.length : rows.filter(train => train.kind === kind).length;
    const button = action(filters, `${label} ${count}`, () => render(kind));
    return {kind, button};
  });
  el('p', '按到站时间排列，始发车按离站时间。次日以列车始发日为准。', body, 'meta');
  const results = el('div', null, body);

  function render(kind) {
    for (const filter of filterButtons) filter.button.setAttribute('aria-pressed', String(filter.kind === kind));
    results.replaceChildren();
    const filtered = kind === 'all' ? rows : rows.filter(train => train.kind === kind);
    if (!filtered.length) {
      el('p', '快照中没有符合条件的列车。', results, 'meta');
      return;
    }
    const table = el('table', null, results, 'station-trains');
    const header = el('tr', null, table.createTHead());
    for (const title of ['车次', '始发 → 终到', '到站', '离站']) el('th', title, header);
    const tbody = table.createTBody();
    for (const train of filtered) {
      const row = el('tr', null, tbody);
      const number = el('td', null, row);
      action(number, train.number, () => showTrip(train.id));
      el('span', stationCallLabels[train.kind], number, `station-call station-call-${train.kind}`);
      const endpoints = el('td', null, row, 'station-endpoints');
      el('span', train.origin, endpoints);
      el('strong', `→ ${train.destination}`, endpoints);
      el('td', showTime(train.arrival), row, 'station-time');
      el('td', showTime(train.departure), row, 'station-time');
    }
  }
  render(initialKind);
}

function renderStation(station) {
  const stationTitle = station.name.endsWith('站') ? station.name : `${station.name}站`;
  const shareKey = station.hasTimetable ? station.name : (station.kid || station.id);
  syncShareState({station: shareKey}, `${stationTitle}${pageBrandSuffix}`);
  section(station.name, true);
  openStationBoard(station);
  if (station.sourceStale) el('p', '原站刷新失败，当前展示上一次成功取得的站卡。', panel, 'meta');
  if (station.pinyin) el('p', station.pinyin, panel, 'station-pinyin');
  if (!station.hasTimetable) {
    el('p', '本站尚未关联本地时刻表。', panel, 'meta');
    if (station.boardCandidate) {
      action(panel, '查看同名同电报码车站的时刻表', () => {
        showStation(station.boardCandidate);
      });
    }
    stationOverview(station, panel);
    return;
  }
  const tabs = el('div', null, panel, 'station-tabs');
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', '车站详情');
  const body = el('div', null, panel, 'station-tab-content');
  const statsState = {line: '', side: 'either'};
  function selectTab(index, kind, drill) {
    for (const [i, tab] of Array.from(tabs.children).entries()) {
      tab.setAttribute('aria-pressed', String(i === index));
    }
    body.replaceChildren();
    if (index === 2) {
      renderStationStats(station, body, statsState, (label, rows) => {
        const position = panel.scrollTop;
        selectTab(1, 'all', {label, rows, position});
        panel.scrollTop = 0;
      });
      return;
    }
    if (index === 1) {
      if (drill) {
        const context = el('div', null, body, 'stats-drilldown');
        el('strong', drill.label, context);
        if (statsState.line) {
          el('span', `${statsState.lineName} · ${stationLineSides[statsState.side]}`, context);
        }
        action(context, '返回统计', () => {
          selectTab(2);
          statsState.request?.then(() => {
            if (body.querySelector('.stats-charts')) panel.scrollTop = drill.position;
          }).catch(() => {});
        });
        action(context, '查看本站全部列车', () => selectTab(1));
      }
      stationTrainList(drill?.rows ?? station.trains, body, kind);
      return;
    }
    const shortcuts = el('div', null, body, 'station-filters');
    for (const [call, label] of Object.entries(stationCallLabels)) {
      const count = station.trains.filter(train => train.kind === call).length;
      action(shortcuts, `${label} ${count}`, () => selectTab(1, call));
    }
    stationOverview(station, body);
  }
  for (const [index,label] of ['概览','列车','统计'].entries()) {
    action(tabs, label, () => selectTab(index));
  }
  selectTab(0);
}

function showStation(id, focusView = followView.station) {
  clearMapSelection(false);
  return updatePanel(() => get('/api/station/' + encodeURIComponent(id)), station => {
    renderStation(station);
    const center=station.mapPosition || (hasPosition(station) && toMapCoordinates([station.lon, station.lat]));
    if (!center) return;
    selectedStation={type:'Feature',properties:{name:station.name,kid:station.kid || station.id},geometry:{type:'Point',coordinates:center}};
    stationSymbols.select();
    if (map && focusView) {
      map.easeTo({center, zoom: Math.max(map.getZoom(), 11.5),
        offset:[0,-mobileFocusShift()]});
    }
  });
}

function stationDistance(station, [lon, lat]) {
  if (!station.mapPosition && !hasPosition(station)) return Infinity;
  const [stationLon, stationLat] = station.mapPosition || toMapCoordinates([station.lon, station.lat]);
  return Math.hypot((stationLon - lon) * Math.cos(lat * Math.PI / 180), stationLat - lat);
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
    filter:['==','parked',false],layout:{
      'icon-image':trainBodyIcon('#7643b5'),'icon-size':selectedTrainScale,'icon-rotate':['get','bearing'],
      'icon-rotation-alignment':'map','icon-allow-overlap':true,'icon-ignore-placement':true
    },paint:{'icon-opacity':['coalesce',['get','opacity'],1]}},'trip-stop-name');
  map.addLayer({id:'selected-train-caption',type:'symbol',source:'selected-train',filter:['has','caption'],layout:{
    'text-field':['get','caption'],'text-font':['Noto Sans Regular'],'text-size':12,
    ...liveTrainLabelPlacement,'text-max-width':128
  },paint:{'text-color':'#492571','text-halo-color':'white','text-halo-width':1.6,'text-opacity':['coalesce',['get','opacity'],1]}},stationSymbols.nameLayers[0]);
  return map.getSource('selected-train');
}

function bindMiddleButtonCamera(map) {
  const canvas=map.getCanvas();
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
      map.stop();
      gesture.started=true;
    }
    gesture.x=event.clientX;
    gesture.y=event.clientY;
    map.jumpTo({bearing:map.getBearing()-dx*0.12,
      pitch:Math.max(map.getMinPitch(),Math.min(map.getMaxPitch(),map.getPitch()+dy*0.096))});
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
  const localAsset = path => siteRoot + path.replace(/^\//, '');
  style.sprite = localAsset(style.sprite);
  style.glyphs = localAsset(style.glyphs);
  for (const source of Object.values(style.sources)) {
    if (source.tiles) source.tiles=source.tiles.map(localAsset);
  }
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
  map.addControl(new mapboxgl.ScaleControl({unit: 'metric'}));
  map.addControl(new mapboxgl.AttributionControl({
    customAttribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors · 铁路底图 <a href="http://cnrail.geogv.org/zhcn/">中国铁路地图</a> · 时刻表 <a href="https://github.com/wensimehrp/chinese-railway-gtfs">中国铁路 GTFS / CC BY 4.0</a>'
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
    for (const stationLayer of ['station-pax-245-LT','station-pax-01-LT']) {
      map.moveLayer(stationLayer);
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
    const layers = ['selected-station-ring', 'selected-station-name', ...stationSymbols.nameLayers, 'trip-stop-name', 'trip-stop-number', 'trip-stop', 'station-pax-01-LT', 'station-pax-245-LT'].filter(id => map.getLayer(id));
    if (!layers.length) { clearMapSelection(); return; }
    const feature = map.queryRenderedFeatures(event.point, {layers})[0];
    if (!feature) {
      if (map.getLayer('selected-train-heading') && map.queryRenderedFeatures(event.point,
          {layers:['selected-train-heading','selected-train-caption']}).length) {
        setPanelWindow('info');
        liveTimeline.trainCamera?.selectOnMap();
        return;
      }
      if (regionLive.selectPoint(event)) return;
      // Only a direct hit selects a railway. Empty pixels beside it dismiss the panel.
      const nameOf = feature => feature.properties.rail || feature.properties['name:zh'];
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
