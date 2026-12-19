'use strict';

const gpsLocate = (() => {
  const accuracySourceId = 'gps-accuracy';
  const accuracyFillId = 'gps-accuracy-fill';
  const accuracyLineId = 'gps-accuracy-line';
  const emptyCollection = () => ({type: 'FeatureCollection', features: []});

  const statusToast = document.querySelector('#gps-status');
  const pill = document.querySelector('#gps-train-pill');

  let state = 'off'; // 'off' | 'locating' | 'follow' | 'located'
  let watchId = null;
  let button = null;
  let marker = null;
  let markerEl = null;
  let coneEl = null;
  let toastTimer = null;

  // Strictly in-memory only — never persisted, never sent over network, never put in URL.
  let latestFix = null; // {lon, lat, mapCoord, accuracy, speedKmh, heading, timestamp}
  let previousFix = null;
  let hasCenteredOnce = false;
  let currentMatch = null; // {id, day, number, prefix, distanceM, bearingDiff, scheduledSpeedKmh, gpsSpeedKmh, label}
  let dismissedKey = null;
  let lastMatchEval = 0;
  const listeners = new Set();

  function metersBetweenWgs84(lon1, lat1, lon2, lat2) {
    const rad = Math.PI / 180;
    const meanLat = (lat1 + lat2) * 0.5 * rad;
    const dx = (lon2 - lon1) * rad * 6371008.8 * Math.cos(meanLat);
    const dy = (lat2 - lat1) * rad * 6371008.8;
    return Math.hypot(dx, dy);
  }

  function bearingBetweenWgs84(lon1, lat1, lon2, lat2) {
    const rad = Math.PI / 180;
    const meanLat = (lat1 + lat2) * 0.5 * rad;
    const dx = (lon2 - lon1) * Math.cos(meanLat);
    const dy = lat2 - lat1;
    return (Math.atan2(dx, dy) * 180 / Math.PI + 360) % 360;
  }

  function angleDiff(a, b) {
    const d = Math.abs(((a - b) % 360 + 540) % 360 - 180);
    return d;
  }

  function accuracyCircleFeature(lon, lat, radiusMeters) {
    const r = Math.max(8, Math.min(3000, radiusMeters || 0));
    const rad = Math.PI / 180;
    const dLat = r / 111320;
    const dLon = r / (111320 * Math.max(0.15, Math.cos(lat * rad)));
    const ring = [];
    const steps = 48;
    for (let i = 0; i <= steps; i++) {
      const a = (i / steps) * Math.PI * 2;
      ring.push(toMapCoordinates([lon + Math.cos(a) * dLon, lat + Math.sin(a) * dLat]));
    }
    return {
      type: 'FeatureCollection',
      features: [{type: 'Feature', geometry: {type: 'Polygon', coordinates: [ring]}, properties: {}}]
    };
  }

  function showToast(message, sticky = false) {
    if (!statusToast) return;
    clearTimeout(toastTimer);
    statusToast.textContent = message;
    statusToast.hidden = !message;
    if (message && !sticky) {
      toastTimer = setTimeout(() => {
        statusToast.hidden = true;
      }, 4500);
    }
  }

  function clearToast() {
    clearTimeout(toastTimer);
    if (statusToast) {
      statusToast.textContent = '';
      statusToast.hidden = true;
    }
  }

  function syncButton() {
    if (!button) return;
    button.dataset.state = state;
    button.setAttribute('aria-pressed', String(state !== 'off'));
    const labels = {
      off: '定位我的位置（纯本地，不上传）',
      locating: '正在本地定位… 再次点击取消',
      follow: '定位跟随中 · 再次点击关闭定位',
      located: '已定位 · 点击回到我的位置'
    };
    button.setAttribute('aria-label', labels[state]);
    button.title = labels[state];
  }

  function notifyListeners() {
    for (const fn of listeners) {
      try { fn(); } catch {}
    }
  }

  function ensureLayers() {
    if (!map || map.getSource(accuracySourceId) || !map.getLayer('trip-stop')) return;
    map.addSource(accuracySourceId, {type: 'geojson', data: emptyCollection()});
    map.addLayer({
      id: accuracyFillId,
      type: 'fill',
      source: accuracySourceId,
      paint: {'fill-color': '#1b6ef3', 'fill-opacity': 0.14}
    }, 'trip-stop');
    map.addLayer({
      id: accuracyLineId,
      type: 'line',
      source: accuracySourceId,
      paint: {'line-color': '#1b6ef3', 'line-opacity': 0.42, 'line-width': 1.25}
    }, 'trip-stop');
  }

  function ensureMarker() {
    if (marker || !map) return;
    markerEl = document.createElement('div');
    markerEl.className = 'gps-user-marker';
    markerEl.setAttribute('aria-hidden', 'true');
    coneEl = document.createElement('span');
    coneEl.className = 'gps-heading-cone';
    coneEl.hidden = true;
    const pulse = document.createElement('span');
    pulse.className = 'gps-user-pulse';
    const dot = document.createElement('span');
    dot.className = 'gps-user-dot';
    markerEl.append(coneEl, pulse, dot);
    marker = new mapboxgl.Marker({element: markerEl, anchor: 'center'});
  }

  function renderLocationOnMap() {
    if (!map) return;
    ensureLayers();
    const src = map.getSource(accuracySourceId);
    if (!latestFix || state === 'off') {
      if (src) src.setData(emptyCollection());
      if (marker) {
        marker.remove();
        marker = null;
        markerEl = null;
        coneEl = null;
      }
      return;
    }
    if (src) {
      src.setData(latestFix.accuracy > 5
        ? accuracyCircleFeature(latestFix.lon, latestFix.lat, latestFix.accuracy)
        : emptyCollection());
    }
    ensureMarker();
    marker.setLngLat(latestFix.mapCoord).addTo(map);
    const showHeading = Number.isFinite(latestFix.heading) &&
      Number.isFinite(latestFix.speedKmh) && latestFix.speedKmh >= 3;
    if (coneEl) {
      coneEl.hidden = !showHeading;
      if (showHeading) {
        const visualBearing = latestFix.heading - (map.getBearing() || 0);
        coneEl.style.transform = `translateX(-50%) rotate(${visualBearing.toFixed(1)}deg)`;
      }
    }
  }

  function centerOnUser(initial = false) {
    if (!map || !latestFix) return;
    const targetZoom = initial
      ? Math.max(12.5, Math.min(15, map.getZoom() < 12.5 ? 13 : map.getZoom()))
      : Math.max(map.getZoom(), 12.5);
    const shift = typeof mobileFocusShift === 'function' ? mobileFocusShift() : 0;
    const options = {
      center: latestFix.mapCoord,
      zoom: targetZoom,
      duration: initial ? 650 : 350
    };
    if (shift) options.offset = [0, -shift];
    map.easeTo(options);
  }

  function computeKinematics(coords, timestamp) {
    let speedKmh = Number.isFinite(coords.speed) && coords.speed >= 0 ? coords.speed * 3.6 : null;
    let heading = Number.isFinite(coords.heading) && coords.heading >= 0 && coords.heading <= 360
      ? coords.heading % 360
      : null;

    if (previousFix && timestamp > previousFix.timestamp) {
      const dt = (timestamp - previousFix.timestamp) / 1000;
      const dist = metersBetweenWgs84(previousFix.lon, previousFix.lat, coords.longitude, coords.latitude);
      const accuracyOk = (coords.accuracy || 0) <= 150 && (previousFix.accuracy || 0) <= 150;
      if (dt >= 1.5 && dt <= 25 && accuracyOk) {
        if (speedKmh === null) speedKmh = (dist / dt) * 3.6;
        if (heading === null && dist >= 15) {
          heading = bearingBetweenWgs84(previousFix.lon, previousFix.lat, coords.longitude, coords.latitude);
        }
      }
    }
    return {speedKmh, heading};
  }

  function selectedKey() {
    const sel = typeof liveTimeline !== 'undefined' ? liveTimeline.selectedTrain : null;
    return sel?.id && sel?.day ? sel.id + '/' + sel.day : null;
  }

  function renderPill() {
    if (!pill) return;
    const activeSel = selectedKey();
    const m = currentMatch;
    if (!m || state === 'off' || (activeSel && activeSel === m.key) || dismissedKey === m.key) {
      pill.hidden = true;
      pill.replaceChildren();
      return;
    }
    const sig = [
      m.key, m.number, Math.round(m.gpsSpeedKmh),
      m.scheduledSpeedKmh != null ? Math.round(m.scheduledSpeedKmh) : ''
    ].join('|');
    if (!pill.hidden && pill.dataset.sig === sig) return;
    pill.dataset.sig = sig;
    pill.replaceChildren();

    const badge = document.createElement('span');
    badge.className = 'gps-train-badge';
    badge.textContent = m.number;
    const tone = (typeof trainClasses !== 'undefined' && trainClasses[m.prefix]?.[1]) || '#236553';
    badge.style.background = tone;

    const info = document.createElement('span');
    info.className = 'gps-train-meta';
    const sched = Number.isFinite(m.scheduledSpeedKmh)
      ? ` · 推算 ${Math.round(m.scheduledSpeedKmh)} km/h`
      : '';
    info.textContent = `附近同向 · GPS ${Math.round(m.gpsSpeedKmh)} km/h${sched}`;

    const openBtn = document.createElement('button');
    openBtn.type = 'button';
    openBtn.className = 'gps-train-open';
    openBtn.textContent = '查看车次';
    openBtn.onclick = () => {
      unlockFollow();
      if (typeof showTrip === 'function') {
        showTrip(m.id, m.day, 'region', false);
      }
      renderPill();
    };

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'gps-train-dismiss';
    closeBtn.setAttribute('aria-label', '关闭附近列车提示');
    closeBtn.title = '本次不再提示此车次';
    closeBtn.textContent = '×';
    closeBtn.onclick = () => {
      dismissedKey = m.key;
      renderPill();
    };

    pill.append(badge, info, openBtn, closeBtn);
    pill.hidden = false;
  }

  function evaluateTrainMatch(force = false) {
    if (state === 'off' || !latestFix || typeof liveTimeline === 'undefined' || !liveTimeline.isLive) {
      if (currentMatch) {
        currentMatch = null;
        renderPill();
        notifyListeners();
      }
      return;
    }
    const nowMs = performance.now();
    if (!force && nowMs - lastMatchEval < 450) return;
    lastMatchEval = nowMs;

    const speedKmh = latestFix.speedKmh;
    const minSpeed = currentMatch ? 18 : 25;
    if (!Number.isFinite(speedKmh) || speedKmh < minSpeed) {
      if (currentMatch) {
        currentMatch = null;
        renderPill();
        notifyListeners();
      }
      return;
    }

    const candidates = [];
    if (typeof regionLive !== 'undefined' && typeof regionLive.activeTrains === 'function') {
      for (const train of regionLive.activeTrains()) {
        if (!train.parked && train.coord) candidates.push(train);
      }
    }
    const sel = liveTimeline.selectedTrain;
    if (sel && !sel.parked && sel.coord && !candidates.some(t => t.id === sel.id && t.day === sel.day)) {
      candidates.push(sel);
    }

    const maxDist = Math.min(2500, Math.max(800, (latestFix.accuracy || 0) * 2.5 + 600));
    let best = null;
    for (const train of candidates) {
      const [twLon, twLat] = fromMapCoordinates(train.coord[0], train.coord[1]);
      const dist = metersBetweenWgs84(latestFix.lon, latestFix.lat, twLon, twLat);
      if (dist > maxDist) continue;

      let headingDiff = 0;
      if (Number.isFinite(latestFix.heading) && Number.isFinite(train.bearing)) {
        headingDiff = angleDiff(latestFix.heading, train.bearing);
        if (headingDiff > 45) continue;
      }

      let speedPenalty = 0;
      if (Number.isFinite(train.speedKmh) && train.speedKmh > 0) {
        speedPenalty = Math.abs(speedKmh - train.speedKmh) * 3;
      }
      const key = train.id + '/' + train.day;
      const stickyBonus = currentMatch && currentMatch.key === key ? -150 : 0;
      const score = dist + headingDiff * 12 + speedPenalty + stickyBonus;
      if (!best || score < best.score) {
        best = {
          key,
          id: train.id,
          day: train.day,
          number: train.number,
          prefix: train.prefix || train.number?.[0] || '',
          distanceM: dist,
          headingDiff,
          scheduledSpeedKmh: Number.isFinite(train.speedKmh) ? train.speedKmh : null,
          gpsSpeedKmh: speedKmh,
          label: train.label || train.number,
          score
        };
      }
    }

    currentMatch = best;
    renderPill();
    notifyListeners();
  }

  function handlePosition(position) {
    if (state === 'off') return;
    const {coords, timestamp} = position;
    if (!Number.isFinite(coords.longitude) || !Number.isFinite(coords.latitude)) return;
    const ts = Number.isFinite(timestamp) ? timestamp : Date.now();
    const {speedKmh, heading} = computeKinematics(coords, ts);
    const fix = {
      lon: coords.longitude,
      lat: coords.latitude,
      mapCoord: toMapCoordinates([coords.longitude, coords.latitude]),
      accuracy: Number.isFinite(coords.accuracy) ? coords.accuracy : 0,
      speedKmh,
      heading,
      timestamp: ts
    };
    if (!latestFix || ts - latestFix.timestamp >= 1500) {
      previousFix = latestFix;
    }
    latestFix = fix;
    clearToast();

    const firstFix = !hasCenteredOnce;
    if (state === 'locating') {
      state = 'follow';
      syncButton();
    }
    renderLocationOnMap();
    if (state === 'follow') {
      hasCenteredOnce = true;
      centerOnUser(firstFix);
    }
    evaluateTrainMatch(true);
  }

  function handleError(error) {
    const code = error?.code;
    let message = '暂未获取到定位信号，请稍后重试。';
    if (code === 1) message = '未授予浏览器定位权限（定位仅在本地使用、绝不上传）。';
    else if (code === 2) message = '当前设备暂无法获取定位信号，请稍后重试。';
    else if (code === 3) message = '定位超时，请移至开阔处后重试。';
    stop(false);
    showToast(message);
  }

  function start() {
    if (!navigator.geolocation || typeof navigator.geolocation.watchPosition !== 'function') {
      showToast('当前浏览器不支持定位功能。');
      return;
    }
    if (typeof matchMedia === 'function' && matchMedia('(max-width:680px)').matches &&
        typeof sidebar !== 'undefined' && sidebar?.dataset.window === 'search' &&
        typeof setPanelWindow === 'function') {
      setPanelWindow('closed');
    }
    if (typeof liveTimeline !== 'undefined' && liveTimeline.trainCamera?.detachForGps) {
      liveTimeline.trainCamera.detachForGps();
    }
    state = 'locating';
    hasCenteredOnce = false;
    dismissedKey = null;
    syncButton();
    showToast('正在本地定位…', true);
    try {
      watchId = navigator.geolocation.watchPosition(handlePosition, handleError, {
        enableHighAccuracy: true,
        maximumAge: 5000,
        timeout: 15000
      });
    } catch {
      handleError({code: 2});
    }
  }

  function stop(clearMessage = true) {
    if (watchId !== null && navigator.geolocation?.clearWatch) {
      try { navigator.geolocation.clearWatch(watchId); } catch {}
    }
    watchId = null;
    state = 'off';
    latestFix = null;
    previousFix = null;
    hasCenteredOnce = false;
    currentMatch = null;
    dismissedKey = null;
    syncButton();
    renderLocationOnMap();
    renderPill();
    if (clearMessage) clearToast();
    notifyListeners();
  }

  function unlockFollow() {
    if (state === 'follow') {
      state = 'located';
      syncButton();
    }
  }

  function onButtonClick() {
    if (state === 'off') {
      start();
    } else if (state === 'located') {
      if (typeof liveTimeline !== 'undefined' && liveTimeline.trainCamera?.detachForGps) {
        liveTimeline.trainCamera.detachForGps();
      }
      state = 'follow';
      syncButton();
      centerOnUser(false);
    } else {
      stop(true);
    }
  }

  const control = {
    onAdd() {
      const container = document.createElement('div');
      container.className = 'mapboxgl-ctrl mapboxgl-ctrl-group gps-ctrl';
      button = document.createElement('button');
      button.id = 'gps-locate';
      button.type = 'button';
      button.className = 'gps-locate-button';
      button.innerHTML =
        '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false">' +
        '<circle cx="12" cy="12" r="4"/>' +
        '<circle cx="12" cy="12" r="8" stroke-opacity=".35"/>' +
        '<path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>' +
        '</svg>';
      button.onclick = onButtonClick;
      syncButton();
      container.append(button);
      return container;
    },
    onRemove() {
      stop(true);
      button = null;
    }
  };

  function install() {
    if (!map) return;
    ensureLayers();
    map.on('dragstart', unlockFollow);
    map.on('rotate', () => {
      if (latestFix && state !== 'off') renderLocationOnMap();
    });
    if (statusToast) {
      statusToast.onclick = clearToast;
    }
  }

  function selectedTrainBadge(tripId, serviceDate) {
    if (state === 'off' || !latestFix || !currentMatch || !tripId || !serviceDate) return '';
    if (currentMatch.key !== tripId + '/' + serviceDate) return '';
    if (!Number.isFinite(latestFix.speedKmh)) return '';
    return `GPS 实测 ${Math.round(latestFix.speedKmh)} km/h（仅本地计算）`;
  }

  window.addEventListener('pagehide', () => stop(true));

  return {
    control,
    install,
    stop,
    unlockFollow,
    onTrainsUpdated() {
      if (state !== 'off' && latestFix) evaluateTrainMatch(false);
    },
    onSelectionChanged() {
      renderPill();
      notifyListeners();
    },
    onUpdate(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    selectedTrainBadge,
    get state() { return state; },
    get match() { return currentMatch ? {...currentMatch} : null; },
    get position() {
      return latestFix ? {
        lon: latestFix.lon,
        lat: latestFix.lat,
        mapCoord: [...latestFix.mapCoord],
        accuracy: latestFix.accuracy,
        speedKmh: latestFix.speedKmh,
        heading: latestFix.heading
      } : null;
    }
  };
})();
