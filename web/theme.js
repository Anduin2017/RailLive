'use strict';

const themeControl = (() => {
  const STORAGE_KEY = 'rails.theme';
  const VALID_PREFS = new Set(['auto', 'light', 'dark']);
  const LIGHT_THEME_COLOR = '#236553';
  const DARK_THEME_COLOR = '#0d131a';
  const DARK_HALO = 'rgba(13, 19, 26, 0.92)';

  const DARK_MAP_PAINT = {
    background: {'background-color': '#0d131a'},
    ocean: {'fill-color': '#08111d'},
    water: {'fill-color': '#08111d'},
    mud: {'fill-color': '#101b27', 'fill-opacity': 0.45},
    'landuse-transport': {'fill-color': '#151c26'},
    'landuse-industrial': {'fill-color': '#141a24'},
    park: {'fill-color': '#11211b', 'fill-opacity': 0.55},
    landcover_grass: {'fill-color': '#11221b'},
    aerodromebound: {'fill-color': '#171f2a', 'fill-outline-color': '#263242'},
    'waterway-river': {'line-color': '#0b1829'},
    'waterway-minor-sream': {'line-color': '#0b1829'},
    'highway-primary-casing': {'line-color': '#181e27'},
    'highway-trunk-casing': {'line-color': '#181e27'},
    'highway-motorway-casing': {'line-color': '#1d1c19'},
    'highway-service': {'line-color': '#18202a', 'line-opacity': 0.75},
    'highway-minor': {'line-color': '#1a222d', 'line-opacity': 0.8},
    'highway-tertiary': {'line-color': '#1e2733'},
    'highway-secondary': {'line-color': '#212b38'},
    'highway-trunk-primary-link': {'line-color': '#252e3b'},
    'highway-primary': {'line-color': '#273140'},
    'highway-trunk': {'line-color': '#293342'},
    'highway-motorway': {'line-color': '#322e25'},
    building: {'fill-color': {base: 1, stops: [[15.5, '#161e28'], [16, '#1c2633']]}},
    'building-top': {'fill-color': '#19222e', 'fill-outline-color': '#263445'},
    'aeroway-runway': {'line-color': '#2f3b4c'},
    'aeroway-taxiway': {'line-color': '#2a3544'},
    admin2b: {'line-color': '#5a6b80'},
    'admin2b-disputed': {'line-color': '#677a90'},
    admin4b: {'line-color': '#303d4e'},
    ocean_poi: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#9cc8ff', '#5383b3']},
    water_poi: {'text-color': '#5c92c7'},
    waterway_text: {'text-color': '#5c92c7'},
    settlement_village: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#c7dcff', '#72808f'], 'text-halo-color': DARK_HALO},
    admin3_poi: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#c7dcff', '#7c8fa3'], 'text-halo-color': DARK_HALO},
    admin2_poi: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#c7dcff', '#6c7e92'], 'text-halo-color': DARK_HALO},
    admin1_poi: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#c7dcff', '#879bb0'], 'text-halo-color': DARK_HALO},
    admin1_impt: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#c7dcff', '#92a6bc'], 'text-halo-color': DARK_HALO},
    admin_capital: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#c7dcff', '#9ab0c7'], 'text-halo-color': DARK_HALO},
    admin_capital_global: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff', '#b8cae0'], 'text-halo-color': DARK_HALO},
    country_poi: {'text-color': '#c7d6e8', 'text-halo-color': DARK_HALO},
    settlement_poi: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff', '#a2b5c9'], 'text-halo-color': DARK_HALO},
    misc_poi: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff', '#90a4b8'], 'text-halo-color': DARK_HALO},
    imptpoi: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff', '#9bb0c4'], 'text-halo-color': DARK_HALO},
    metropoi: {'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff', '#9bb0c4'], 'text-halo-color': DARK_HALO},
    osm_platform: {'fill-color': '#2a3441', 'fill-outline-color': '#445468'},
    osm_rail_yard: {'line-color': '#596a7e'},
    osm_bridge_casing: {'line-color': '#05080d'},
    osm_bridge_deck: {'line-color': '#212b38'},
    osm_rail_hsr_low: {'line-color': '#ff4d2e'},
    osm_rail_hsr_surface: {'line-color': '#ff4d2e'},
    osm_rail_hsr_tunnel: {'line-color': '#d9624c'},
    osm_rail_rr_low: {'line-color': '#ffa828'},
    osm_rail_rr_surface: {'line-color': '#ffa828'},
    osm_rail_rr_tunnel: {'line-color': '#c98c36'},
    osm_rail_r_low: {'line-color': '#38c958'},
    osm_rail_r_surface: {'line-color': '#38c958'},
    osm_rail_r_tunnel: {'line-color': '#2e8f45'},
    osm_rail_r2_low: {'line-color': '#50d46f'},
    osm_rail_r2_surface: {'line-color': '#50d46f'},
    osm_rail_r2_tunnel: {'line-color': '#3b9150'},
    osm_subway_text: {'text-halo-color': DARK_HALO},
    osm_rail_r2_text: {'text-color': '#62e07e', 'text-halo-color': DARK_HALO},
    osm_rail_r_text: {'text-color': '#52db70', 'text-halo-color': DARK_HALO},
    osm_rail_rr_text: {'text-color': '#ffc057', 'text-halo-color': DARK_HALO},
    osm_rail_hsr_text: {'text-color': '#ff795e', 'text-halo-color': DARK_HALO},
    'rail-detail-track': {'line-color': '#ff5a3c'},
    'rail-detail-name': {'text-color': '#ff795e', 'text-halo-color': DARK_HALO},
    'rail-detail-junction': {'circle-color': '#6b7e96', 'circle-stroke-color': '#0d131a'},
    'rail-detail-label': {'text-color': '#9eb2c6', 'text-halo-color': DARK_HALO},
    'station-pax-sub-LT-name': {
      'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff',
        ['case', ['==', ['get', 'type'], 'S2'], '#6cb4ff', ['==', ['get', 'type'], 'S4'], '#6cb4ff',
          ['==', ['get', 'type'], 'M2'], '#e3be78', '#b5c6d8']],
      'text-halo-color': DARK_HALO
    },
    'station-pax-245-LT-name': {
      'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff',
        ['case', ['==', ['get', 'type'], 'S2'], '#6cb4ff', ['==', ['get', 'type'], 'S4'], '#6cb4ff',
          ['==', ['get', 'type'], 'M2'], '#e3be78', '#b5c6d8']],
      'text-halo-color': DARK_HALO
    },
    'station-pax-mid-LT-name': {
      'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff',
        ['case', ['==', ['get', 'type'], 'S2'], '#6cb4ff', ['==', ['get', 'type'], 'S4'], '#6cb4ff',
          ['==', ['get', 'type'], 'M2'], '#e3be78', '#b5c6d8']],
      'text-halo-color': DARK_HALO
    },
    'station-pax-01-LT-name': {
      'text-color': ['case', ['==', ['feature-state', 'hover'], true], '#ffffff',
        ['case', ['==', ['get', 'type'], 'S0'], '#eef6ff', ['==', ['get', 'type'], 'M1'], '#e3be78',
          ['==', ['get', 'type'], 'F1'], '#8b9eb3', '#6cb4ff']],
      'text-halo-color': DARK_HALO
    },
    'selected-station-name': {'text-color': '#cda8ff', 'text-halo-color': DARK_HALO},
    'trip-line': {'line-color': ['case', ['has', 'railway'], '#ff8533', '#b07cff']},
    'trip-estimate': {'line-color': ['case', ['has', 'railway'], '#ff8533', '#b07cff']},
    'trip-stop': {'circle-color': ['case', ['has', 'railway'], '#ff8533', '#b07cff'], 'circle-stroke-color': '#0d131a'},
    'trip-stop-name': {'text-color': ['case', ['has', 'railway'], '#ffa35c', '#cfa8ff'], 'text-halo-color': DARK_HALO},
    'region-dot': {'circle-stroke-color': '#0d131a'},
    'selected-train-caption': {'text-color': '#f5ecff', 'text-halo-color': 'rgba(10, 15, 22, 0.96)', 'text-halo-width': 2.2},
    'gps-accuracy-fill': {'fill-color': '#4da3ff', 'fill-opacity': 0.18},
    'gps-accuracy-line': {'line-color': '#64b0ff', 'line-opacity': 0.6},
    'spotter-radius-fill': {'fill-color': '#38bdf8', 'fill-opacity': 0.16},
    'spotter-radius-ring': {'line-color': '#38bdf8'},
    'spotter-pin': {'circle-color': '#fbbf24', 'circle-stroke-color': '#0d131a'}
  };

  const mediaQuery = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  const savedLightPaint = new Map();
  const listeners = new Set();
  let boundMap = null;

  function resolveTheme(pref, systemDark) {
    if (pref === 'dark' || pref === 'light') return pref;
    return systemDark ? 'dark' : 'light';
  }

  function readUrlOverride() {
    if (typeof location === 'undefined') return null;
    try {
      const value = new URLSearchParams(location.search).get('theme')?.trim().toLowerCase();
      return VALID_PREFS.has(value) ? value : null;
    } catch {
      return null;
    }
  }

  function readStoredPref() {
    try {
      const stored = localStorage.getItem(STORAGE_KEY);
      if (VALID_PREFS.has(stored)) return stored;
    } catch {}
    return 'auto';
  }

  const urlOverride = readUrlOverride();
  let preference = urlOverride || readStoredPref();
  let activeTheme = resolveTheme(preference, Boolean(mediaQuery?.matches));

  function syncDocument() {
    if (typeof document === 'undefined') return;
    document.documentElement.dataset.theme = activeTheme;
    document.documentElement.dataset.themePref = preference;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', activeTheme === 'dark' ? DARK_THEME_COLOR : LIGHT_THEME_COLOR);
  }

  function syncControls() {
    if (typeof document === 'undefined') return;
    const toggleBtn = document.querySelector('#theme-toggle');
    if (toggleBtn) {
      const dark = activeTheme === 'dark';
      toggleBtn.setAttribute('aria-pressed', String(dark));
      const label = dark ? '切换浅色主题' : '切换深色主题';
      toggleBtn.setAttribute('aria-label', label);
      toggleBtn.title = label;
    }
    for (const button of document.querySelectorAll('[data-theme-option]')) {
      button.setAttribute('aria-pressed', String(button.dataset.themeOption === preference));
    }
  }

  function applyPaintOverrides(targetMap, layerId, overrides, dark) {
    if (!targetMap.getLayer(layerId)) return;
    let saved = savedLightPaint.get(layerId);
    if (!saved) {
      saved = {};
      savedLightPaint.set(layerId, saved);
    }
    for (const [prop, darkVal] of Object.entries(overrides)) {
      if (!(prop in saved)) {
        saved[prop] = targetMap.getPaintProperty(layerId, prop);
      }
      const nextVal = dark ? darkVal : saved[prop];
      targetMap.setPaintProperty(layerId, prop, nextVal === undefined ? null : nextVal);
    }
  }

  function applyToStyle(style) {
    if (!style?.layers) return style;
    const dark = activeTheme === 'dark';
    for (const layer of style.layers) {
      const overrides = DARK_MAP_PAINT[layer.id];
      if (!overrides) continue;
      if (!savedLightPaint.has(layer.id)) {
        const saved = {};
        for (const prop of Object.keys(overrides)) {
          saved[prop] = layer.paint ? layer.paint[prop] : undefined;
        }
        savedLightPaint.set(layer.id, saved);
      }
      if (dark) {
        layer.paint = {...layer.paint, ...overrides};
      }
    }
    return style;
  }

  function applyToMap(targetMap = boundMap) {
    if (!targetMap) return;
    boundMap = targetMap;
    const dark = activeTheme === 'dark';
    for (const [layerId, overrides] of Object.entries(DARK_MAP_PAINT)) {
      applyPaintOverrides(targetMap, layerId, overrides, dark);
    }
    if (targetMap.getLayer('region-label')) {
      const isDebug = typeof routingDebug !== 'undefined' && routingDebug;
      applyPaintOverrides(targetMap, 'region-label', {
        'text-color': isDebug ? ['case', ['==', ['get', 'fallback'], true], '#ff66e0', '#e6f0f8'] : '#e6f0f8',
        'text-halo-color': DARK_HALO
      }, dark);
    }
  }

  function applyAll() {
    const next = resolveTheme(preference, Boolean(mediaQuery?.matches));
    activeTheme = next;
    syncDocument();
    syncControls();
    if (boundMap) applyToMap(boundMap);
    for (const fn of listeners) fn(activeTheme, preference);
  }

  function setPreference(nextPref, persist = true) {
    if (!VALID_PREFS.has(nextPref)) return;
    preference = nextPref;
    if (persist) {
      try { localStorage.setItem(STORAGE_KEY, preference); } catch {}
    }
    applyAll();
  }

  function toggle() {
    setPreference(activeTheme === 'dark' ? 'light' : 'dark', true);
  }

  function bindControls() {
    if (typeof document === 'undefined') return;
    const toggleBtn = document.querySelector('#theme-toggle');
    if (toggleBtn) toggleBtn.onclick = toggle;
    for (const button of document.querySelectorAll('[data-theme-option]')) {
      button.onclick = () => setPreference(button.dataset.themeOption, true);
    }
    syncControls();
  }

  function onChange(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  syncDocument();
  if (mediaQuery?.addEventListener) {
    mediaQuery.addEventListener('change', () => {
      if (preference === 'auto') applyAll();
    });
  }

  return {
    DARK_MAP_PAINT,
    STORAGE_KEY,
    resolveTheme,
    isDark: () => activeTheme === 'dark',
    getTheme: () => activeTheme,
    getPreference: () => preference,
    setPreference,
    toggle,
    applyToStyle,
    applyToMap,
    bindControls,
    onChange
  };
})();

if (typeof module !== 'undefined' && module.exports) {
  module.exports = themeControl;
}
