'use strict';

const blankPreference='rails.blankBasemap';
let baseMode='map';
try { if (localStorage.getItem(blankPreference)==='true') baseMode='blank'; } catch {}
const satelliteButton = document.querySelector('#satellite-basemap');
const fastButton = document.querySelector('#fast-basemap');
const ormButton = document.querySelector('#orm-basemap');
const blankButton = document.querySelector('#blank-basemap');

function setupBasemaps(layers, scenerySource) {
  const status = document.querySelector('#basemap-status');
  const satelliteId = 'eox-sentinel-satellite';
  const scenery = layers.filter(layer=>layer.source==='scenery');
  const credit = document.querySelector('#orm-credit');
  const replacedTracks = layers.filter(layer => layer.source === 'rail-detail' ||
    ['rail','platform','subway'].includes(layer['source-layer']));
  const previousVisibility = new Map();
  let stopOverlay;
  let ormLimited = false;
  let loadingTimer, fallbackMode = 'map';
  let showingImagery = false;

  function syncButtons() {
    for (const [mode,button] of [['blank',blankButton],['map',fastButton],['orm',ormButton],['satellite',satelliteButton]])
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
        if (layer.source==='rail-detail' || layer.source==='stations') continue;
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
    if (typeof themeControl !== 'undefined') themeControl.applyToMap(map);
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
      if (typeof constructionRail !== 'undefined') constructionRail.setSuppressed(false);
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
    if (baseMode==='orm') return;
    if (ormLimited) { setStatus('OpenRailwayMap 已限流，请稍后再试。'); return; }
    if (!navigator.onLine) { setStatus('OpenRailwayMap 需要联网。'); return; }
    if (baseMode==='satellite') {
      clearTimeout(loadingTimer);
      showingImagery = false;
      if (map.getLayer(satelliteId)) map.removeLayer(satelliteId);
      if (map.getSource(satelliteId)) map.removeSource(satelliteId);
      fallbackMode = fallbackMode === 'blank' ? 'blank' : 'map';
    } else {
      fallbackMode = baseMode;
    }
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
      if (typeof constructionRail !== 'undefined') constructionRail.setSuppressed(true);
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
  fastButton.onclick = () => showOffline('map');
  satelliteButton.onclick = showSatellite;
  ormButton.onclick = showOpenRailwayMap;
  blankButton.onclick = () => showOffline('blank');
  satelliteButton.disabled = fastButton.disabled = ormButton.disabled = blankButton.disabled = false;
  showOffline(baseMode);
}
