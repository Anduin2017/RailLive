'use strict';

// Origin-Destination Dual-Box Autocomplete Picker & Map Click-to-Pick Controller
// Powers:
//   1. Search sidebar "查车/站/线 | 站到站" mode switch with dual From/To inputs,
//      keyboard-navigable station autocomplete, inline swap, hot corridor presets,
//      and direct click-on-map station picking.
//   2. In-place "改起止" dual-box editor inside an active A -> B result panel.
// Pure helpers are exported via module.exports for Node unit testing.

const PAIR_HOT_PRESETS = [
  {fromId: 'NKH', fromName: '南京南', toId: 'ICW', toName: '成都东'},
  {fromId: 'VNP', fromName: '北京南', toId: 'AOH', toName: '上海虹桥'},
  {fromId: 'AOH', fromName: '上海虹桥', toId: 'IZQ', toName: '广州南'},
  {fromId: 'BXP', fromName: '北京西', toId: 'ICW', toName: '成都东'}
];

function filterStationCandidates(stations, excludeId = '', limit = 6) {
  if (!Array.isArray(stations)) return [];
  const seen = new Set();
  const out = [];
  for (const st of stations) {
    if (!st || st.sourceOnly || !st.id || !st.name) continue;
    if (excludeId && st.id === excludeId) continue;
    if (seen.has(st.id)) continue;
    seen.add(st.id);
    out.push(st);
    if (out.length >= limit) break;
  }
  return out;
}

function stepPickerHighlight(currentIndex, delta, count) {
  if (!(count > 0)) return -1;
  if (currentIndex < 0) return delta >= 0 ? 0 : count - 1;
  return (currentIndex + delta + count) % count;
}

if (typeof document !== 'undefined') {
  window.stationPairPicker = (() => {
    const PIN_SVG =
      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
      '<path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/><circle cx="12" cy="10" r="3"/></svg>';
    const SWAP_SVG =
      '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
      '<path d="M7 4v16M7 4l-3 3M7 4l3 3M17 20V4M17 20l-3-3M17 20l3-3"/></svg>';
    const TEMP_SOURCE = 'station-pair-pick-temp';
    const TEMP_LAYERS = ['station-pair-pick-label', 'station-pair-pick-pin'];

    let pickingState = null; // {slot: 'from'|'to', controller, reopenWindow}
    let homeController = null;
    let bannerTimer = null;

    function removeTempPin() {
      if (typeof map === 'undefined' || !map) return;
      for (const id of TEMP_LAYERS) {
        if (map.getLayer(id)) map.removeLayer(id);
      }
      if (map.getSource(TEMP_SOURCE)) map.removeSource(TEMP_SOURCE);
    }

    function showTempPin(station, role) {
      if (typeof map === 'undefined' || !map || !station) return;
      const coord = Array.isArray(station.mapPosition) && station.mapPosition.length >= 2
        ? station.mapPosition
        : Number.isFinite(station.lon) && Number.isFinite(station.lat)
          ? (typeof toMapCoordinates === 'function' ? toMapCoordinates([station.lon, station.lat]) : [station.lon, station.lat])
          : null;
      if (!coord) return;
      const dark = document.documentElement.dataset.theme === 'dark';
      const data = {
        type: 'FeatureCollection',
        features: [{
          type: 'Feature',
          properties: {role, label: `${role === 'origin' ? '始' : '终'} · ${station.name}`},
          geometry: {type: 'Point', coordinates: coord}
        }]
      };
      if (!map.getSource(TEMP_SOURCE)) {
        map.addSource(TEMP_SOURCE, {type: 'geojson', data});
      } else {
        map.getSource(TEMP_SOURCE).setData(data);
      }
      if (!map.getLayer('station-pair-pick-pin')) {
        map.addLayer({
          id: 'station-pair-pick-pin',
          type: 'circle',
          source: TEMP_SOURCE,
          paint: {
            'circle-radius': 8,
            'circle-color': ['case', ['==', ['get', 'role'], 'origin'], '#10b981', '#e11d48'],
            'circle-stroke-width': 2.5,
            'circle-stroke-color': dark ? '#0d131a' : '#ffffff'
          }
        });
      }
      if (!map.getLayer('station-pair-pick-label')) {
        map.addLayer({
          id: 'station-pair-pick-label',
          type: 'symbol',
          source: TEMP_SOURCE,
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
    }

    function renderPickBanner(customMsg = '') {
      const banner = document.querySelector('#pair-pick-banner');
      if (!banner) return;
      if (!pickingState) {
        banner.hidden = true;
        banner.replaceChildren();
        return;
      }
      const {slot, controller} = pickingState;
      const fromName = controller.getFrom()?.name || '';
      const toName = controller.getTo()?.name || '';
      let text = customMsg;
      if (!text) {
        if (slot === 'from') {
          text = toName ? `到达站 ${toName} · 请在地图点击出发站` : '请在地图上点击出发站';
        } else {
          text = fromName ? `出发站 ${fromName} · 请在地图点击到达站` : '请在地图上点击到达站';
        }
      }
      banner.replaceChildren();
      el('span', text, banner);
      action(banner, '取消', () => cancelPicking(true), 'spotter-banner-cancel');
      banner.hidden = false;
    }

    function setPicking(slot, controller) {
      if (typeof railSpotter !== 'undefined' && railSpotter.picking) {
        railSpotter.setPicking(false);
      }
      if (pickingState && pickingState.slot === slot && pickingState.controller === controller) {
        cancelPicking(true);
        return;
      }
      const prevWindow = typeof sidebar !== 'undefined' ? sidebar.dataset.window : 'search';
      pickingState = {slot, controller, reopenWindow: prevWindow};
      controller.syncPickButtons(slot);
      if (typeof map !== 'undefined' && map?.getCanvas) {
        map.getCanvas().style.cursor = 'crosshair';
      }
      // On narrow mobile screens, fold sidebar out of the way so the full map is tappable.
      if (window.innerWidth <= 680 && typeof setPanelWindow === 'function') {
        setPanelWindow('closed');
      }
      // If the opposite endpoint is already chosen, drop a live pin on the map for instant spatial context.
      const opposite = slot === 'to' ? controller.getFrom() : controller.getTo();
      if (opposite) showTempPin(opposite, slot === 'to' ? 'origin' : 'dest');
      renderPickBanner();
    }

    function cancelPicking(restoreMobileSidebar = false) {
      clearTimeout(bannerTimer);
      if (!pickingState) return;
      const prev = pickingState;
      pickingState = null;
      prev.controller.syncPickButtons(null);
      removeTempPin();
      renderPickBanner();
      if (typeof map !== 'undefined' && map?.getCanvas) {
        map.getCanvas().style.cursor = '';
      }
      if (restoreMobileSidebar && window.innerWidth <= 680 && prev.reopenWindow && typeof setPanelWindow === 'function') {
        setPanelWindow(prev.reopenWindow);
      }
    }

    async function resolveClickedStation(event) {
      if (typeof map === 'undefined' || !map) return null;
      const pad = 14;
      const box = [
        [event.point.x - pad, event.point.y - pad],
        [event.point.x + pad, event.point.y + pad]
      ];
      const baseLayers = typeof stationSymbols !== 'undefined'
        ? [...stationSymbols.nameLayers, ...stationSymbols.baseLayers]
        : [];
      const hitLayers = [
        'station-pair-pin', 'station-pair-label',
        'selected-station-ring', 'selected-station-name',
        'trip-stop-name', 'trip-stop',
        'rail-detail-junction',
        ...baseLayers
      ].filter(id => map.getLayer(id));
      if (!hitLayers.length) return null;

      const features = map.queryRenderedFeatures(box, {layers: hitLayers});
      if (!features.length) return null;

      const clickPt = [event.lngLat.lng, event.lngLat.lat];
      for (const f of features) {
        const p = f.properties || {};
        const directId = p.stationId || p.kid || p.id;
        if (directId && typeof directId === 'string') {
          try {
            const st = await get('/api/station/' + encodeURIComponent(directId));
            if (st?.hasTimetable && st.trains?.length) return st;
            if (st?.boardCandidate) {
              const cand = await get('/api/station/' + encodeURIComponent(st.boardCandidate));
              if (cand?.hasTimetable && cand.trains?.length) return cand;
            }
          } catch {}
        }
        const rawName = p['name:zh'] || p.name;
        if (rawName && typeof rawName === 'string') {
          const stripped = rawName.length > 2 && rawName.endsWith('站') ? rawName.slice(0, -1) : rawName;
          try {
            const hits = await get('/api/search?' + new URLSearchParams({q: stripped, scope: 'station'}));
            const list = filterStationCandidates(hits?.stations || [], '', 8);
            const exacts = list.filter(s => s.name === rawName || s.name === stripped);
            const pool = exacts.length ? exacts : list;
            if (pool.length) {
              const chosen = pool.reduce((best, item) =>
                stationDistance(item, clickPt) < stationDistance(best, clickPt) ? item : best
              );
              const full = await get('/api/station/' + encodeURIComponent(chosen.id));
              if (full?.hasTimetable && full.trains?.length) return full;
            }
          } catch {}
        }
      }
      return null;
    }

    function handleMapClick(event) {
      if (!pickingState) return false;
      const snapshot = pickingState;
      void resolveClickedStation(event).then(station => {
        if (pickingState !== snapshot) return;
        if (!station) {
          clearTimeout(bannerTimer);
          renderPickBanner('附近未点中带时刻表的车站，请放大地图点击车站圆点或站名');
          bannerTimer = setTimeout(() => {
            if (pickingState === snapshot) renderPickBanner();
          }, 2200);
          return;
        }
        const {slot, controller} = snapshot;
        const other = slot === 'from' ? controller.getTo() : controller.getFrom();
        if (other && other.id === station.id) {
          renderPickBanner(`出发站与到达站不能相同（${station.name}），请另选一座车站`);
          return;
        }
        controller.setStation(slot, station);
        if (slot === 'from' && !controller.getTo()) {
          showTempPin(station, 'origin');
          pickingState = {...snapshot, slot: 'to'};
          controller.syncPickButtons('to');
          renderPickBanner();
          return;
        }
        if (slot === 'to' && !controller.getFrom()) {
          showTempPin(station, 'dest');
          pickingState = {...snapshot, slot: 'from'};
          controller.syncPickButtons('from');
          renderPickBanner();
          return;
        }
        const fromSt = controller.getFrom();
        const toSt = controller.getTo();
        cancelPicking(false);
        if (fromSt && toSt) {
          void stationPair.openByStations(fromSt, toSt, {
            dateStr: controller.dateStr || undefined,
            focusView: true
          });
        }
      });
      return true;
    }

    // Create a self-contained dual-box origin/destination picker with autocomplete, keyboard
    // navigation, inline clear buttons, swap button, map click-to-pick, and optional presets.
    function createDualPicker(opts = {}) {
      const idPrefix = opts.idPrefix || 'pair-picker';
      let fromStation = opts.initialFrom || null;
      let toStation = opts.initialTo || null;
      const dateStr = opts.dateStr || '';
      const showPresets = Boolean(opts.showPresets);

      const root = document.createElement('form');
      root.className = 'pair-dual-picker';
      root.setAttribute('role', 'search');
      root.setAttribute('aria-label', '站到站起止站选择');

      const grid = el('div', null, root, 'pair-dual-grid');
      const fieldsCol = el('div', null, grid, 'pair-dual-fields');

      const suggestBox = document.createElement('div');
      suggestBox.className = 'pair-dual-suggest';
      suggestBox.setAttribute('role', 'listbox');
      suggestBox.hidden = true;

      let activeSlot = null;
      let activeMatches = [];
      let activeIdx = -1;
      let searchTimer = null;
      let searchReq = 0;

      const slotEls = {};

      function syncFieldState(slot) {
        const s = slotEls[slot];
        const st = slot === 'from' ? fromStation : toStation;
        s.row.dataset.locked = String(Boolean(st));
        s.clearBtn.hidden = !s.input.value;
      }

      function hideSuggest() {
        suggestBox.hidden = true;
        suggestBox.replaceChildren();
        activeMatches = [];
        activeIdx = -1;
      }

      function paintActiveHighlight() {
        const items = suggestBox.querySelectorAll('.pair-dual-option');
        items.forEach((btn, i) => {
          btn.setAttribute('aria-selected', String(i === activeIdx));
        });
        if (activeIdx >= 0 && items[activeIdx]) {
          items[activeIdx].scrollIntoView({block: 'nearest'});
        }
      }

      function chooseCandidate(slot, station) {
        setStation(slot, station);
        hideSuggest();
        const other = slot === 'from' ? toStation : fromStation;
        if (other && other.id !== station.id) {
          void submitPair();
        } else {
          const nextSlot = slot === 'from' ? 'to' : 'from';
          slotEls[nextSlot].input.focus();
        }
      }

      function renderSuggest(slot, list) {
        activeSlot = slot;
        activeMatches = list;
        activeIdx = list.length ? 0 : -1;
        suggestBox.replaceChildren();
        if (!list.length) {
          suggestBox.hidden = true;
          return;
        }
        for (const [idx, st] of list.entries()) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'pair-dual-option';
          btn.setAttribute('role', 'option');
          btn.setAttribute('aria-selected', String(idx === 0));
          const left = el('span', st.name, btn, 'pair-dual-opt-name');
          if (st.location) el('small', st.location, left, 'pair-dual-opt-loc');
          el('small', st.id, btn, 'pair-dual-opt-code');
          btn.onmousedown = ev => ev.preventDefault();
          btn.onclick = () => chooseCandidate(slot, st);
          btn.onmouseenter = () => {
            activeIdx = idx;
            paintActiveHighlight();
          };
          suggestBox.append(btn);
        }
        suggestBox.hidden = false;
      }

      function buildRow(slot, placeholder, label) {
        const row = el('div', null, fieldsCol, `pair-dual-row pair-dual-row-${slot}`);
        const dot = el('span', '', row, `pair-dual-dot pair-dual-dot-${slot}`);
        dot.setAttribute('aria-hidden', 'true');

        const input = document.createElement('input');
        input.type = 'text';
        input.id = `${idPrefix}-${slot}`;
        input.className = 'pair-dual-input';
        input.placeholder = placeholder;
        input.autocomplete = 'off';
        input.spellcheck = false;
        input.setAttribute('aria-label', label);
        input.value = slot === 'from' ? (fromStation?.name || '') : (toStation?.name || '');

        const clearBtn = document.createElement('button');
        clearBtn.type = 'button';
        clearBtn.className = 'pair-dual-clear';
        clearBtn.textContent = '×';
        clearBtn.setAttribute('aria-label', `清空${label}`);
        clearBtn.hidden = !input.value;
        clearBtn.onclick = () => {
          setStation(slot, null);
          input.value = '';
          syncFieldState(slot);
          hideSuggest();
          input.focus();
        };

        const pinBtn = document.createElement('button');
        pinBtn.type = 'button';
        pinBtn.id = `${idPrefix}-${slot}-pin`;
        pinBtn.className = 'pair-dual-pin';
        pinBtn.innerHTML = PIN_SVG;
        pinBtn.title = `在地图上点击选择${label}`;
        pinBtn.setAttribute('aria-label', `在地图上点击选择${label}`);
        pinBtn.setAttribute('aria-pressed', 'false');
        pinBtn.onclick = () => setPicking(slot, controller);

        row.append(input, clearBtn, pinBtn);

        input.oninput = () => {
          if (slot === 'from') fromStation = null;
          else toStation = null;
          syncFieldState(slot);
          clearTimeout(searchTimer);
          const raw = input.value.trim();
          if (!raw) {
            hideSuggest();
            return;
          }
          const req = ++searchReq;
          searchTimer = setTimeout(async () => {
            try {
              const stripped = raw.length > 2 && raw.endsWith('站') ? raw.slice(0, -1) : raw;
              const hits = await get('/api/search?' + new URLSearchParams({q: stripped, scope: 'station'}));
              if (req !== searchReq) return;
              const otherId = slot === 'from' ? (toStation?.id || '') : (fromStation?.id || '');
              renderSuggest(slot, filterStationCandidates(hits?.stations || [], otherId, 6));
            } catch {
              if (req === searchReq) hideSuggest();
            }
          }, 100);
        };

        input.onkeydown = ev => {
          if (!suggestBox.hidden && activeSlot === slot && activeMatches.length) {
            if (ev.key === 'ArrowDown') {
              ev.preventDefault();
              activeIdx = stepPickerHighlight(activeIdx, 1, activeMatches.length);
              paintActiveHighlight();
              return;
            }
            if (ev.key === 'ArrowUp') {
              ev.preventDefault();
              activeIdx = stepPickerHighlight(activeIdx, -1, activeMatches.length);
              paintActiveHighlight();
              return;
            }
            if (ev.key === 'Enter' && activeIdx >= 0 && activeMatches[activeIdx]) {
              ev.preventDefault();
              chooseCandidate(slot, activeMatches[activeIdx]);
              return;
            }
            if (ev.key === 'Escape') {
              ev.preventDefault();
              hideSuggest();
              return;
            }
          }
        };

        input.onblur = () => {
          setTimeout(() => {
            if (document.activeElement !== slotEls.from.input && document.activeElement !== slotEls.to.input) {
              hideSuggest();
            }
          }, 120);
        };

        slotEls[slot] = {row, input, clearBtn, pinBtn};
        syncFieldState(slot);
      }

      buildRow('from', '出发站 · 输入站名或右侧点图', '出发站');
      buildRow('to', '到达站 · 输入站名或右侧点图', '到达站');

      const swapBtn = document.createElement('button');
      swapBtn.type = 'button';
      swapBtn.id = `${idPrefix}-swap`;
      swapBtn.className = 'pair-dual-swap';
      swapBtn.innerHTML = SWAP_SVG;
      swapBtn.title = '交换出发站与到达站';
      swapBtn.setAttribute('aria-label', '交换出发站与到达站');
      swapBtn.onclick = () => {
        const prevFrom = fromStation;
        const prevFromVal = slotEls.from.input.value;
        fromStation = toStation;
        toStation = prevFrom;
        slotEls.from.input.value = slotEls.to.input.value;
        slotEls.to.input.value = prevFromVal;
        syncFieldState('from');
        syncFieldState('to');
        hideSuggest();
      };
      grid.append(swapBtn);

      root.append(suggestBox);

      const submitBtn = document.createElement('button');
      submitBtn.type = 'submit';
      submitBtn.id = `${idPrefix}-submit`;
      submitBtn.className = 'pair-dual-submit';
      submitBtn.textContent = opts.submitLabel || '查询直达与对比径路';
      root.append(submitBtn);

      const errorNote = el('p', '', root, 'pair-dual-error');
      errorNote.hidden = true;

      if (showPresets) {
        const presets = el('div', null, root, 'pair-presets');
        el('span', '热门多径路对比', presets, 'pair-presets-title');
        const chips = el('div', null, presets, 'pair-presets-chips');
        for (const p of PAIR_HOT_PRESETS) {
          action(chips, `${p.fromName} → ${p.toName}`, () => {
            cancelPicking(false);
            void stationPair.openByIds(p.fromId, p.toId, {focusView: true});
          }, 'pair-preset-chip');
        }
      }

      function setStation(slot, station) {
        if (slot === 'from') fromStation = station;
        else toStation = station;
        slotEls[slot].input.value = station?.name || '';
        syncFieldState(slot);
        errorNote.hidden = true;
      }

      function syncPickButtons(pickingSlot) {
        slotEls.from.pinBtn.setAttribute('aria-pressed', String(pickingSlot === 'from'));
        slotEls.to.pinBtn.setAttribute('aria-pressed', String(pickingSlot === 'to'));
      }

      async function submitPair() {
        hideSuggest();
        errorNote.hidden = true;
        cancelPicking(false);
        const rawFrom = slotEls.from.input.value.trim();
        const rawTo = slotEls.to.input.value.trim();
        if (!rawFrom || !rawTo) {
          errorNote.textContent = !rawFrom ? '请先输入或点地图选择出发站' : '请先输入或点地图选择到达站';
          errorNote.hidden = false;
          (!rawFrom ? slotEls.from.input : slotEls.to.input).focus();
          return;
        }
        if (fromStation && toStation) {
          if (fromStation.id === toStation.id) {
            errorNote.textContent = `出发站与到达站相同（${fromStation.name}），请另选一站`;
            errorNote.hidden = false;
            return;
          }
          await stationPair.openByIds(fromStation.id, toStation.id, {
            dateStr: dateStr || undefined,
            focusView: true
          });
          return;
        }
        const ok = await stationPair.openByNames(rawFrom, rawTo, {
          dateStr: dateStr || undefined,
          explicit: true,
          arrow: true,
          focusView: true
        });
        if (!ok) {
          errorNote.textContent = '未找到匹配的车站，请从下拉列表选择或点地图图标选站';
          errorNote.hidden = false;
        }
      }

      root.onsubmit = ev => {
        ev.preventDefault();
        void submitPair();
      };

      const controller = {
        el: root,
        dateStr,
        getFrom: () => fromStation,
        getTo: () => toStation,
        setStation,
        syncPickButtons,
        focusFrom: () => slotEls.from.input.focus(),
        focusTo: () => slotEls.to.input.focus()
      };
      return controller;
    }

    function setSearchMode(mode, focusInput = false) {
      const sb = document.querySelector('#sidebar');
      const searchForm = document.querySelector('#search');
      const homeHost = document.querySelector('#pair-home-picker');
      const tabs = document.querySelectorAll('.search-mode-tab');
      if (!sb || !searchForm || !homeHost) return;
      const isPair = mode === 'pair';
      sb.dataset.searchMode = isPair ? 'pair' : 'single';
      searchForm.hidden = isPair;
      homeHost.hidden = !isPair;
      for (const tab of tabs) {
        tab.setAttribute('aria-pressed', String(tab.dataset.searchMode === sb.dataset.searchMode));
      }
      if (isPair && typeof panel !== 'undefined' && panel.hasChildNodes()) {
        panel.replaceChildren();
      }
      if (!isPair) cancelPicking(false);
      if (focusInput) {
        if (isPair) homeController?.focusFrom();
        else document.querySelector('#query')?.focus({preventScroll: true});
      }
    }

    function install() {
      const homeHost = document.querySelector('#pair-home-picker');
      if (homeHost && !homeController) {
        homeController = createDualPicker({idPrefix: 'home-pair', showPresets: true});
        homeHost.replaceChildren(homeController.el);
      }
      for (const tab of document.querySelectorAll('.search-mode-tab')) {
        tab.onclick = () => setSearchMode(tab.dataset.searchMode, true);
      }
      document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && pickingState) {
          event.preventDefault();
          cancelPicking(true);
        }
      });
      setSearchMode('single', false);
    }

    return {
      get picking() { return pickingState ? pickingState.slot : null; },
      install,
      setSearchMode,
      createDualPicker,
      handleMapClick,
      cancelPicking
    };
  })();
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    PAIR_HOT_PRESETS,
    filterStationCandidates,
    stepPickerHighlight
  };
}
