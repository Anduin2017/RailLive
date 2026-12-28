'use strict';

// Hub Dispatch Theater Mode (hotkey F) and 2m track-following Train Light Trails (#5).
// Pure trail geometry and speed-cycling helpers are exported via module.exports for Node testing.

const THEATER_SPEED_STEPS = [1, 4, 8, 16, 32];
const LIGHT_TRAILS_STORAGE_KEY = 'rails.lightTrails';
const THEATER_HUB_PRESETS = [
  {name: '郑州东', center: [113.7785, 34.7594], zoom: 13.4},
  {name: '南京南', center: [118.7982, 31.9687], zoom: 13.6},
  {name: '春申所', center: [121.3588, 31.0882], zoom: 14.2}
];

function cycleTheaterSpeed(currentSpeed) {
  const cur = Math.abs(Number(currentSpeed) || 1);
  for (let i = 0; i < THEATER_SPEED_STEPS.length; i++) {
    if (THEATER_SPEED_STEPS[i] > cur + 0.01) return THEATER_SPEED_STEPS[i];
  }
  return THEATER_SPEED_STEPS[0];
}

// Compute physically scaled trail wake length along the track (in metres),
// extending clearly past a 418m 16-car consist even at 1x and glowing dramatically at 8x..32x.
function computeTrailLengthMeters(playbackRate, speedKmh) {
  const speedMps = Math.max(20, (Number.isFinite(speedKmh) ? speedKmh : 140) / 3.6);
  const rateAbs = Math.max(1, Math.abs(Number.isFinite(playbackRate) ? playbackRate : 1));
  const trailSec = Math.min(64, 22 + Math.log2(rateAbs) * 11);
  return Math.max(1100, Math.min(6000, Math.round(420 + speedMps * trailSec)));
}

function trailStepDistM(a, b) {
  const cosLat = Math.max(0.15, Math.cos(((a[1] + b[1]) * 0.5) * Math.PI / 180));
  return 111320 * Math.hypot((b[0] - a[0]) * cosLat, b[1] - a[1]);
}

// Sample a moving train's curved OSM track wake into 3 tapered opacity bands (far, mid, hot core).
function buildTrainLightTrailFeatures(headFeature, atMeters, coordFn, playbackRate, speedKmh) {
  if (!headFeature?.properties || headFeature.properties.parked) return [];
  if (!Number.isFinite(atMeters) || typeof coordFn !== 'function') return [];

  const trailLen = computeTrailLengthMeters(playbackRate, speedKmh);
  const samples = 9;
  const stepM = trailLen / samples;
  const maxAllowedJumpM = Math.max(650, stepM * 2.8);

  // Walk backward from the train nose along the continuous track curve, stopping cleanly at any discontinuity.
  const pts = [];
  for (let k = 0; k <= samples; k++) {
    const pt = coordFn(atMeters - k * stepM);
    if (!Array.isArray(pt) || !Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) break;
    if (pts.length > 0 && trailStepDistM(pts[pts.length - 1], pt) > maxAllowedJumpM) break;
    pts.push(pt);
  }
  if (pts.length < 2) return [];

  const prefix = headFeature.properties.prefix || '';
  const baseOpacity = Number.isFinite(headFeature.properties.opacity) ? headFeature.properties.opacity : 1;
  const bands = [
    {from: 0, to: 0.36, opacity: 0.84, widthScale: 1.0},
    {from: 0.28, to: 0.70, opacity: 0.44, widthScale: 0.85},
    {from: 0.62, to: 1.0, opacity: 0.18, widthScale: 0.65}
  ];

  const out = [];
  const lastIdx = pts.length - 1;
  for (let b = 0; b < bands.length; b++) {
    const band = bands[b];
    const i0 = Math.floor(band.from * lastIdx);
    const i1 = Math.min(lastIdx, Math.ceil(band.to * lastIdx));
    if (i1 <= i0) continue;
    const coords = pts.slice(i0, i1 + 1);
    out.push({
      type: 'Feature',
      properties: {
        prefix,
        band: b,
        opacity: Math.round(baseOpacity * band.opacity * 1000) / 1000,
        widthScale: band.widthScale
      },
      geometry: {type: 'LineString', coordinates: coords}
    });
  }
  return out;
}

if (typeof document !== 'undefined') {
  window.theaterMode = (() => {
    let active = false;
    let trailsEnabled = false;
    let hudTimer = null;
    let lastTrainCount = 0;

    try {
      trailsEnabled = localStorage.getItem(LIGHT_TRAILS_STORAGE_KEY) === 'true';
    } catch {}

    function syncTrailControls() {
      const settingsInput = document.querySelector('#map-light-trails');
      if (settingsInput) settingsInput.checked = trailsEnabled;
      const hudBtn = document.querySelector('#theater-trails-btn');
      if (hudBtn) hudBtn.setAttribute('aria-pressed', String(trailsEnabled));
    }

    function setLightTrails(nextVal, silent = false) {
      trailsEnabled = Boolean(nextVal);
      try {
        localStorage.setItem(LIGHT_TRAILS_STORAGE_KEY, String(trailsEnabled));
      } catch {}
      syncTrailControls();
      if (typeof regionLive !== 'undefined' && typeof liveTimeline !== 'undefined') {
        regionLive.tick(liveTimeline.time(), true);
      }
      if (!silent && typeof quickAccess !== 'undefined') {
        quickAccess.showToast(trailsEnabled ? '已开启车流光轨余晖（8×~32× 加速效果最佳）' : '已关闭车流光轨余晖');
      }
      return trailsEnabled;
    }

    function updateHud() {
      const hud = document.querySelector('#theater-hud');
      if (!hud || !active) return;
      const clockEl = hud.querySelector('.theater-clock');
      const countEl = hud.querySelector('.theater-count');
      const playBtn = hud.querySelector('#theater-play-btn');
      const speedBtn = hud.querySelector('#theater-speed-btn');
      const hubsRow = hud.querySelector('.theater-hubs');

      if (typeof liveTimeline !== 'undefined') {
        const t = liveTimeline.time();
        const local = liveTimeline.iso(t);
        if (clockEl) clockEl.textContent = `${local.slice(5, 10)} ${local.slice(11, 19)}`;
        const rate = liveTimeline.playbackRate;
        const speedAbs = Math.max(1, Math.round(Math.abs(rate) || Number(document.querySelector('#live-speed')?.value) || 1));
        if (playBtn) {
          playBtn.textContent = liveTimeline.playing ? '⏸' : '▶';
          playBtn.title = liveTimeline.playing ? '暂停播放 (Space)' : '继续播放 (Space)';
          playBtn.setAttribute('aria-label', playBtn.title);
        }
        if (speedBtn) {
          speedBtn.textContent = `${speedAbs}×`;
          speedBtn.title = `切换倍速（当前 ${speedAbs}×，点击循环 1×~32×）`;
        }
      }
      const zoom = typeof map !== 'undefined' && map ? map.getZoom() : 0;
      if (countEl) {
        countEl.textContent = zoom < 5.5
          ? '放大或选枢纽看车流'
          : `视野内 ${lastTrainCount} 趟`;
      }
      if (hubsRow) {
        hubsRow.hidden = zoom >= 9.5;
      }
    }

    function ensureHud() {
      let hud = document.querySelector('#theater-hud');
      if (hud) return hud;
      hud = document.createElement('aside');
      hud.id = 'theater-hud';
      hud.className = 'theater-hud';
      hud.setAttribute('aria-label', '剧场调度铭牌');
      hud.hidden = true;

      const mainRow = document.createElement('div');
      mainRow.className = 'theater-row';
      const dot = document.createElement('span');
      dot.className = 'theater-dot';
      dot.setAttribute('aria-hidden', 'true');
      const clockEl = document.createElement('strong');
      clockEl.className = 'theater-clock';
      const countEl = document.createElement('span');
      countEl.className = 'theater-count';

      const playBtn = document.createElement('button');
      playBtn.id = 'theater-play-btn';
      playBtn.type = 'button';
      playBtn.className = 'theater-btn';
      playBtn.onclick = () => {
        if (typeof liveTimeline === 'undefined') return;
        if (liveTimeline.playing) liveTimeline.jump(liveTimeline.time());
        else {
          const sp = Number(document.querySelector('#live-speed')?.value) || 1;
          liveTimeline.playAt(liveTimeline.time(), sp);
        }
        updateHud();
      };

      const speedBtn = document.createElement('button');
      speedBtn.id = 'theater-speed-btn';
      speedBtn.type = 'button';
      speedBtn.className = 'theater-btn';
      speedBtn.onclick = () => {
        if (typeof liveTimeline === 'undefined') return;
        const cur = Number(document.querySelector('#live-speed')?.value) || 1;
        const next = cycleTheaterSpeed(cur);
        liveTimeline.playAt(liveTimeline.time(), next);
        updateHud();
      };

      const trailsBtn = document.createElement('button');
      trailsBtn.id = 'theater-trails-btn';
      trailsBtn.type = 'button';
      trailsBtn.className = 'theater-btn theater-trails-btn';
      trailsBtn.textContent = '光轨';
      trailsBtn.title = '开启或关闭 2m 贴轨车流光轨余晖';
      trailsBtn.setAttribute('aria-pressed', String(trailsEnabled));
      trailsBtn.onclick = () => setLightTrails(!trailsEnabled, true);

      const exitBtn = document.createElement('button');
      exitBtn.id = 'theater-exit-btn';
      exitBtn.type = 'button';
      exitBtn.className = 'theater-btn theater-exit-btn';
      exitBtn.textContent = '退出 F';
      exitBtn.title = '退出纯净观车剧场模式 (F / Esc)';
      exitBtn.onclick = () => setActive(false);

      mainRow.append(dot, clockEl, countEl, playBtn, speedBtn, trailsBtn, exitBtn);

      const hubsRow = document.createElement('div');
      hubsRow.className = 'theater-hubs';
      const hubLabel = document.createElement('span');
      hubLabel.className = 'theater-hub-label';
      hubLabel.textContent = '直达枢纽';
      hubsRow.append(hubLabel);
      for (const hub of THEATER_HUB_PRESETS) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'theater-hub-chip';
        b.textContent = hub.name;
        b.onclick = () => {
          if (typeof map === 'undefined' || !map) return;
          const pt = typeof toMapCoordinates === 'function' ? toMapCoordinates(hub.center) : hub.center;
          map.once('moveend', () => {
            if (typeof liveTimeline !== 'undefined') liveTimeline.refreshPausedMap();
            updateHud();
          });
          map.easeTo({center: pt, zoom: hub.zoom, duration: 650});
        };
        hubsRow.append(b);
      }

      hud.append(mainRow, hubsRow);
      document.body.append(hud);
      return hud;
    }

    function setActive(nextActive) {
      const on = Boolean(nextActive);
      if (on === active) return active;
      active = on;
      const hud = ensureHud();
      document.body.classList.toggle('theater-mode', active);
      hud.hidden = !active;
      const liveBtn = document.querySelector('#live-theater-btn');
      if (liveBtn) liveBtn.setAttribute('aria-pressed', String(active));

      clearInterval(hudTimer);
      hudTimer = null;
      if (active) {
        syncTrailControls();
        updateHud();
        hudTimer = setInterval(updateHud, 500);
      }
      if (typeof map !== 'undefined' && map) {
        requestAnimationFrame(() => map.resize());
      }
      return active;
    }

    function toggle() {
      return setActive(!active);
    }

    function onTrainsUpdated(count) {
      lastTrainCount = Number.isFinite(count) ? count : 0;
      if (active) updateHud();
    }

    function bindControls() {
      const settingsInput = document.querySelector('#map-light-trails');
      if (settingsInput) {
        settingsInput.checked = trailsEnabled;
        settingsInput.onchange = () => setLightTrails(settingsInput.checked, true);
      }
      const liveBtn = document.querySelector('#live-theater-btn');
      if (liveBtn) {
        liveBtn.onclick = () => toggle();
      }
    }

    return {
      get active() { return active; },
      get lightTrails() { return trailsEnabled; },
      setActive,
      toggle,
      setLightTrails,
      onTrainsUpdated,
      bindControls
    };
  })();
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    THEATER_SPEED_STEPS,
    LIGHT_TRAILS_STORAGE_KEY,
    cycleTheaterSpeed,
    computeTrailLengthMeters,
    buildTrainLightTrailFeatures
  };
}
