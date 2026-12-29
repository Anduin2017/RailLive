'use strict';

// Optional Railways Under Construction Dashed Layer (Pure Frontend, Lazy-Loaded).
// Default OFF (0 bytes fetched on initial page load). When enabled via Map Settings,
// keyboard shortcut U, or `?construction=1`, lazily loads pure WGS-84 polyline5 data
// from `./data/construction-rail.json`, projects into RailLive's calibrated map grid
// at runtime, renders publication-grade alternating-dash rail styling (light + dark),
// and supports click-to-inspect popups.

const CONSTRUCTION_STORAGE_KEY = 'rails.showConstruction';
const CONSTRUCTION_DATA_PATH = './data/construction-rail.json';
const CONSTRUCTION_LAYER_IDS = ['osm_construction_casing', 'osm_construction_dash', 'osm_construction_text'];

function decodePolyline5(encoded) {
  const coords = [];
  if (typeof encoded !== 'string' || !encoded.length) return coords;
  let index = 0;
  let lat = 0;
  let lon = 0;
  const len = encoded.length;
  while (index < len) {
    let shift = 0;
    let result = 0;
    let b;
    do {
      b = encoded.charCodeAt(index++) - 63;
      result |= (b & 0x1f) << shift;
      shift += 5;
    } while (b >= 0x20 && index < len);
    lat += (result & 1) ? ~(result >> 1) : (result >> 1);

    shift = 0;
    result = 0;
    do {
      b = encoded.charCodeAt(index++) - 63;
      result |= (b & 0x1f) << shift;
      shift += 5;
    } while (b >= 0x20 && index < len);
    lon += (result & 1) ? ~(result >> 1) : (result >> 1);

    coords.push([lon / 100000, lat / 100000]);
  }
  return coords;
}

function buildConstructionGeoJSON(dataset, projectFn) {
  const project = typeof projectFn === 'function' ? projectFn : coord => coord;
  const features = [];
  const lines = Array.isArray(dataset?.lines) ? dataset.lines : [];
  for (const row of lines) {
    if (!Array.isArray(row) || row.length < 6) continue;
    const [cls, name, speed, openDate, segKm, poly] = row;
    const rawCoords = decodePolyline5(poly);
    if (rawCoords.length < 2) continue;
    const coordinates = rawCoords.map(c => project(c));
    features.push({
      type: 'Feature',
      properties: {
        cls: cls || 'R',
        name: name || '',
        label: name ? `${name} (在建)` : '',
        speed: Number(speed) || 0,
        open: openDate || '',
        km: Number(segKm) || 0
      },
      geometry: {
        type: 'LineString',
        coordinates
      }
    });
  }
  return {type: 'FeatureCollection', features};
}

function formatConstructionInfo(props, updated) {
  const cls = props?.cls || 'R';
  const tierLabel = cls === 'HSR' ? '高速铁路' : cls === 'RR' ? '城际 / 快铁' : '普速铁路';
  const speed = Number(props?.speed) || 0;
  const meta = speed > 0 ? `${tierLabel} · 设计 ${speed} km/h` : tierLabel;
  const open = (props?.open || '').trim();
  const schedule = open ? `预计 ${open} 开通` : '';
  const km = Number(props?.km) || 0;
  const lengthText = km >= 1 ? `本段约 ${km.toFixed(1)} km` : '';
  const source = updated ? `数据来源 OpenStreetMap（${updated}），仅供参考` : '数据来源 OpenStreetMap，仅供参考';
  return {
    title: (props?.name || '').trim() || '未命名在建铁路',
    cls,
    tierLabel,
    meta,
    schedule,
    lengthText,
    source
  };
}

function constructionPaintPalette(dark) {
  return {
    casing: [
      'case',
      ['==', ['get', 'cls'], 'HSR'], dark ? '#ff5a3c' : '#d92600',
      ['==', ['get', 'cls'], 'RR'], dark ? '#ffad33' : '#e07b00',
      dark ? '#42d665' : '#258a20'
    ],
    casingOpacity: dark ? 0.92 : 0.88,
    dash: dark ? '#0d131a' : '#ffffff',
    dashOpacity: dark ? 0.92 : 0.95,
    textColor: [
      'case',
      ['==', ['get', 'cls'], 'HSR'], dark ? '#ff8b73' : '#b82000',
      ['==', ['get', 'cls'], 'RR'], dark ? '#ffc766' : '#b45309',
      dark ? '#66e383' : '#1f7a1c'
    ],
    textHalo: dark ? 'rgba(13, 19, 26, 0.92)' : 'rgba(255, 255, 255, 0.92)'
  };
}

if (typeof document !== 'undefined') {
  window.constructionRail = (() => {
    let enabled = false;
    let suppressed = false;
    let installed = false;
    let loadingPromise = null;
    let cachedGeoJSON = null;
    let datasetMeta = {updated: '', stats: null};
    let activePopup = null;
    let toggleEl = null;

    function readUrlFlag() {
      try {
        const val = new URLSearchParams(location.search).get('construction')?.trim().toLowerCase();
        if (val === '1' || val === 'true' || val === 'on') return true;
        if (val === '0' || val === 'false' || val === 'off') return false;
      } catch {}
      return null;
    }

    function readStoredFlag() {
      try {
        return localStorage.getItem(CONSTRUCTION_STORAGE_KEY) === 'true';
      } catch {
        return false;
      }
    }

    function saveFlag(value) {
      try {
        localStorage.setItem(CONSTRUCTION_STORAGE_KEY, String(Boolean(value)));
      } catch {}
    }

    function isDarkNow() {
      return typeof themeControl !== 'undefined' && themeControl.isDark();
    }

    function syncControl() {
      if (toggleEl) toggleEl.checked = enabled;
      const summary = document.querySelector('#construction-rail-meta');
      if (summary) {
        if (datasetMeta.stats) {
          summary.textContent = `全国 ${datasetMeta.stats.corridors.toLocaleString()} 条在建线路 · ${Math.round(datasetMeta.stats.totalKm).toLocaleString()} 轨公里（OSM ${datasetMeta.updated}）`;
          summary.hidden = false;
        } else {
          summary.hidden = true;
        }
      }
    }

    function closePopup() {
      if (activePopup) {
        activePopup.remove();
        activePopup = null;
      }
    }

    function findAnchorLayerId() {
      if (typeof map === 'undefined' || !map) return undefined;
      for (const id of ['rail-detail-track', 'trip-line', 'station-pax-sub-LT', 'station-pax-01-LT']) {
        if (map.getLayer(id)) return id;
      }
      return undefined;
    }

    function applyTheme(dark = isDarkNow()) {
      if (typeof map === 'undefined' || !map) return;
      const pal = constructionPaintPalette(dark);
      if (map.getLayer('osm_construction_casing')) {
        map.setPaintProperty('osm_construction_casing', 'line-color', pal.casing);
        map.setPaintProperty('osm_construction_casing', 'line-opacity', pal.casingOpacity);
      }
      if (map.getLayer('osm_construction_dash')) {
        map.setPaintProperty('osm_construction_dash', 'line-color', pal.dash);
        map.setPaintProperty('osm_construction_dash', 'line-opacity', pal.dashOpacity);
      }
      if (map.getLayer('osm_construction_text')) {
        map.setPaintProperty('osm_construction_text', 'text-color', pal.textColor);
        map.setPaintProperty('osm_construction_text', 'text-halo-color', pal.textHalo);
      }
    }

    function syncVisibility() {
      if (typeof map === 'undefined' || !map) return;
      const show = enabled && !suppressed;
      const vis = show ? 'visible' : 'none';
      for (const id of CONSTRUCTION_LAYER_IDS) {
        if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', vis);
      }
      if (!show) closePopup();
    }

    function ensureLayers(geojson) {
      if (typeof map === 'undefined' || !map) return;
      if (!map.getSource('construction-rail')) {
        map.addSource('construction-rail', {type: 'geojson', data: geojson, tolerance: 0.4});
      }
      const pal = constructionPaintPalette(isDarkNow());
      const before = findAnchorLayerId();
      const vis = enabled && !suppressed ? 'visible' : 'none';

      if (!map.getLayer('osm_construction_casing')) {
        map.addLayer({
          id: 'osm_construction_casing',
          type: 'line',
          source: 'construction-rail',
          minzoom: 2,
          layout: {'line-cap': 'butt', 'line-join': 'round', visibility: vis},
          paint: {
            'line-color': pal.casing,
            'line-opacity': pal.casingOpacity,
            'line-width': ['interpolate', ['exponential', 1.15], ['zoom'], 3, 1.5, 7, 2.3, 11, 2.9, 15, 3.6, 17, 4.4]
          }
        }, before);
      }
      if (!map.getLayer('osm_construction_dash')) {
        map.addLayer({
          id: 'osm_construction_dash',
          type: 'line',
          source: 'construction-rail',
          minzoom: 2,
          layout: {'line-cap': 'butt', 'line-join': 'round', visibility: vis},
          paint: {
            'line-color': pal.dash,
            'line-opacity': pal.dashOpacity,
            'line-dasharray': [3.2, 3.2],
            'line-width': ['interpolate', ['exponential', 1.15], ['zoom'], 3, 0.8, 7, 1.25, 11, 1.65, 15, 2.1, 17, 2.6]
          }
        }, before);
      }
      if (!map.getLayer('osm_construction_text')) {
        map.addLayer({
          id: 'osm_construction_text',
          type: 'symbol',
          source: 'construction-rail',
          minzoom: 7.5,
          filter: ['!=', ['get', 'label'], ''],
          layout: {
            'symbol-placement': 'line',
            'symbol-spacing': 340,
            'text-field': ['get', 'label'],
            'text-font': ['Open Sans Regular', 'Noto Sans Regular'],
            'text-size': ['interpolate', ['linear'], ['zoom'], 8, 10.5, 14, 12.5],
            'text-letter-spacing': 0.08,
            'text-padding': 8,
            'text-max-angle': 30,
            'text-rotation-alignment': 'map',
            'text-pitch-alignment': 'viewport',
            visibility: vis
          },
          paint: {
            'text-color': pal.textColor,
            'text-halo-color': pal.textHalo,
            'text-halo-width': 1.6,
            'text-halo-blur': 0.3
          }
        }, before);

        map.on('mouseenter', 'osm_construction_casing', () => {
          if (enabled && !suppressed) map.getCanvas().style.cursor = 'pointer';
        });
        map.on('mouseleave', 'osm_construction_casing', () => {
          map.getCanvas().style.cursor = '';
        });
      }
    }

    async function ensureLoaded() {
      if (cachedGeoJSON) {
        ensureLayers(cachedGeoJSON);
        return cachedGeoJSON;
      }
      if (!loadingPromise) {
        const url = new URL(CONSTRUCTION_DATA_PATH, document.baseURI).href;
        loadingPromise = fetch(url)
          .then(resp => {
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            return resp.json();
          })
          .then(data => {
            datasetMeta = {updated: data.updated || '', stats: data.stats || null};
            const proj = typeof toMapCoordinates === 'function' ? toMapCoordinates : coord => coord;
            cachedGeoJSON = buildConstructionGeoJSON(data, proj);
            return cachedGeoJSON;
          })
          .catch(err => {
            loadingPromise = null;
            throw err;
          });
      }
      const geojson = await loadingPromise;
      ensureLayers(geojson);
      syncControl();
      return geojson;
    }

    async function setEnabled(next, persist = true) {
      enabled = Boolean(next);
      if (persist) saveFlag(enabled);
      syncControl();
      if (!enabled) {
        syncVisibility();
        return false;
      }
      if (!installed) return true;
      try {
        await ensureLoaded();
        syncVisibility();
        applyTheme(isDarkNow());
        return true;
      } catch {
        enabled = false;
        syncControl();
        if (typeof quickAccess !== 'undefined') quickAccess.showToast('在建铁路图层加载失败');
        return false;
      }
    }

    function toggle(persist = true) {
      const target = !enabled;
      void setEnabled(target, persist);
      return target;
    }

    function setSuppressed(hidden) {
      suppressed = Boolean(hidden);
      syncVisibility();
    }

    function buildPopupNode(info) {
      const root = document.createElement('div');
      root.className = 'construction-popup-card';
      const head = document.createElement('div');
      head.className = 'construction-popup-head';
      const title = document.createElement('strong');
      title.textContent = info.title;
      const badge = document.createElement('span');
      badge.className = `construction-badge cls-${info.cls.toLowerCase()}`;
      badge.textContent = '在建';
      head.append(title, badge);
      root.append(head);

      const meta = document.createElement('div');
      meta.className = 'construction-popup-meta';
      meta.textContent = info.meta;
      root.append(meta);

      if (info.schedule || info.lengthText) {
        const sub = document.createElement('div');
        sub.className = 'construction-popup-sub';
        sub.textContent = [info.schedule, info.lengthText].filter(Boolean).join(' · ');
        root.append(sub);
      }

      const src = document.createElement('div');
      src.className = 'construction-popup-src';
      src.textContent = info.source;
      root.append(src);
      return root;
    }

    function handleMapClick(event, labelsOnly = false) {
      if (!enabled || suppressed || typeof map === 'undefined' || !map) return false;
      const layers = (labelsOnly ? ['osm_construction_text'] : ['osm_construction_text', 'osm_construction_casing'])
        .filter(id => map.getLayer(id));
      if (!layers.length) return false;
      const pad = labelsOnly ? 2 : 6;
      const bbox = [[event.point.x - pad, event.point.y - pad], [event.point.x + pad, event.point.y + pad]];
      const hits = map.queryRenderedFeatures(bbox, {layers});
      const hit = hits.find(f => f.properties?.name) || hits[0];
      if (!hit) return false;
      const info = formatConstructionInfo(hit.properties, datasetMeta.updated);
      closePopup();
      activePopup = new mapboxgl.Popup({className: 'construction-popup', maxWidth: '280px', closeButton: true})
        .setLngLat(event.lngLat)
        .setDOMContent(buildPopupNode(info))
        .addTo(map);
      return true;
    }

    function bindControls() {
      toggleEl = document.querySelector('#map-show-construction');
      const urlFlag = readUrlFlag();
      enabled = urlFlag !== null ? urlFlag : readStoredFlag();
      syncControl();
      if (toggleEl) {
        toggleEl.onchange = () => {
          void setEnabled(toggleEl.checked, true);
        };
      }
      if (typeof themeControl !== 'undefined') {
        themeControl.onChange(active => applyTheme(active === 'dark'));
      }
    }

    function install() {
      installed = true;
      if (enabled) void setEnabled(true, false);
    }

    return {
      bindControls,
      install,
      setEnabled,
      toggle,
      setSuppressed,
      applyTheme,
      handleMapClick,
      closePopup,
      get enabled() { return enabled; },
      get loaded() { return Boolean(cachedGeoJSON); },
      get stats() {
        return {
          enabled,
          suppressed,
          loaded: Boolean(cachedGeoJSON),
          features: cachedGeoJSON ? cachedGeoJSON.features.length : 0,
          updated: datasetMeta.updated,
          datasetStats: datasetMeta.stats
        };
      }
    };
  })();
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    CONSTRUCTION_STORAGE_KEY,
    CONSTRUCTION_LAYER_IDS,
    decodePolyline5,
    buildConstructionGeoJSON,
    formatConstructionInfo,
    constructionPaintPalette
  };
}
