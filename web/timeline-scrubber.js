'use strict';

// 30-hour cyclic dual-thumb timeline scrubber:
//   [-3h yesterday wing (0%..10%)] + [24h today main (10%..90%)] + [+3h tomorrow wing (90%..100%)]
// Pure geometry helpers are exported via module.exports for Node unit testing.

const SCRUB_DAY_SEC = 86400;
const SCRUB_WING_SEC = 3 * 3600;
const SCRUB_TOTAL_SEC = SCRUB_DAY_SEC + 2 * SCRUB_WING_SEC; // 108000s (30h)
const SCRUB_WING_FRAC = SCRUB_WING_SEC / SCRUB_TOTAL_SEC; // 0.10
const SCRUB_DAY_FRAC = SCRUB_DAY_SEC / SCRUB_TOTAL_SEC;   // 0.80

function clampUnit(value) {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

function normalizeSecOfDay(sec) {
  if (!Number.isFinite(sec)) return 0;
  return ((sec % SCRUB_DAY_SEC) + SCRUB_DAY_SEC) % SCRUB_DAY_SEC;
}

// Compute handle layout for either idle display or active pointer drag.
// Guarantees 0.0 px jump when releasing a drag in any zone (including both +/-3h wings).
function computeScrubberHandles(secOfDay, dragState = null) {
  if (dragState && Number.isFinite(dragState.heldU)) {
    const heldU = clampUnit(dragState.heldU);
    const heldInMain = heldU >= SCRUB_WING_FRAC && heldU <= 1 - SCRUB_WING_FRAC;
    const handles = [{
      id: 'held',
      u: heldU,
      role: heldInMain ? 'primary' : 'relay',
      active: true,
      wing: heldU < SCRUB_WING_FRAC ? 'left' : heldU > 1 - SCRUB_WING_FRAC ? 'right' : null
    }];
    if (heldU >= SCRUB_DAY_FRAC) {
      const twinU = clampUnit(heldU - SCRUB_DAY_FRAC);
      handles.push({
        id: 'twin',
        u: twinU,
        role: twinU >= SCRUB_WING_FRAC ? 'primary' : 'relay',
        active: false,
        wing: twinU < SCRUB_WING_FRAC ? 'left' : null
      });
    } else if (heldU <= 1 - SCRUB_DAY_FRAC) {
      const twinU = clampUnit(heldU + SCRUB_DAY_FRAC);
      handles.push({
        id: 'twin',
        u: twinU,
        role: twinU <= 1 - SCRUB_WING_FRAC ? 'primary' : 'relay',
        active: false,
        wing: twinU > 1 - SCRUB_WING_FRAC ? 'right' : null
      });
    }
    return handles;
  }

  const s = normalizeSecOfDay(secOfDay);
  const mainU = (s + SCRUB_WING_SEC) / SCRUB_TOTAL_SEC;
  const handles = [{
    id: 'main',
    u: mainU,
    role: 'primary',
    active: false,
    wing: null
  }];
  if (s <= SCRUB_WING_SEC) {
    handles.push({
      id: 'relay',
      u: (s + SCRUB_DAY_SEC + SCRUB_WING_SEC) / SCRUB_TOTAL_SEC,
      role: 'relay',
      active: false,
      wing: 'right'
    });
  } else if (s >= SCRUB_DAY_SEC - SCRUB_WING_SEC) {
    handles.push({
      id: 'relay',
      u: (s - (SCRUB_DAY_SEC - SCRUB_WING_SEC)) / SCRUB_TOTAL_SEC,
      role: 'relay',
      active: false,
      wing: 'left'
    });
  }
  return handles;
}

// Compute exact new epoch ms when dragging a grabbed handle by deltaPx pixels across trackWidthPx.
function computeDragTimestamp(anchorTimeMs, anchorU, deltaPx, trackWidthPx) {
  if (!(trackWidthPx > 0) || !Number.isFinite(anchorTimeMs)) {
    return {heldU: clampUnit(anchorU), timeMs: anchorTimeMs};
  }
  const heldU = clampUnit(anchorU + deltaPx / trackWidthPx);
  const deltaSec = Math.round((heldU - anchorU) * SCRUB_TOTAL_SEC);
  return {heldU, timeMs: anchorTimeMs + deltaSec * 1000};
}

// Resolve a click on the bare track (outside handle hitboxes):
// - Left/right +/-3h wings are strictly drag-only (returns null).
// - Safe interior within today's 00:00..24:00 (and at least minGuardPx away from any handle)
//   jumps directly to that second of the current day.
function resolveTrackClick(clickU, trackWidthPx, handles, minGuardPx = 28) {
  if (!(trackWidthPx > 0) || !Number.isFinite(clickU)) return null;
  if (clickU < SCRUB_WING_FRAC || clickU > 1 - SCRUB_WING_FRAC) return null;
  const guardU = minGuardPx / trackWidthPx;
  for (const h of handles || []) {
    if (Math.abs(clickU - h.u) < guardU) return null;
  }
  const secOfDay = Math.round(clickU * SCRUB_TOTAL_SEC - SCRUB_WING_SEC);
  return Math.max(0, Math.min(SCRUB_DAY_SEC - 1, secOfDay));
}

if (typeof document !== 'undefined') {
  window.createTimelineScrubber = function createTimelineScrubber(opts) {
    const root = opts.root;
    const dateInput = opts.dateInput;
    const getTime = opts.getTime;
    const setTime = opts.setTime;
    const iso = opts.iso;
    const midnight = opts.midnight;

    if (!root) {
      return {sync() {}, get dragging() { return false; }};
    }

    const rail = root.querySelector('.live-scrubber-rail');
    const thumbA = root.querySelector('[data-thumb="0"]');
    const thumbB = root.querySelector('[data-thumb="1"]');
    const bubble = root.querySelector('.live-scrub-bubble');
    const thumbs = [thumbA, thumbB];

    let drag = null;
    let lastDayStr = '';
    let rollTimer = null;
    let currentHandles = [];

    function flashDateRollover() {
      if (!dateInput) return;
      dateInput.classList.remove('date-rolled');
      void dateInput.offsetWidth;
      dateInput.classList.add('date-rolled');
      clearTimeout(rollTimer);
      rollTimer = setTimeout(() => dateInput.classList.remove('date-rolled'), 520);
    }

    function applyHandles(handles, timeMs, dateStr) {
      currentHandles = handles;
      const ordered = drag && drag.thumbIndex === 1
        ? [handles[1] || null, handles[0] || null]
        : [handles[0] || null, handles[1] || null];
      for (let i = 0; i < thumbs.length; i++) {
        const node = thumbs[i];
        const h = ordered[i];
        if (!node) continue;
        if (!h) {
          node.hidden = true;
          continue;
        }
        node.hidden = false;
        node.style.left = `${(h.u * 100).toFixed(4)}%`;
        node.dataset.role = h.role;
        node.dataset.active = String(Boolean(h.active));
        node.dataset.wing = h.wing || '';
        const hint = h.wing === 'left'
          ? '左侧跨日接力游标：向右拖进入次日，向左拖回到前一日'
          : h.wing === 'right'
            ? '右侧跨日接力游标：向左拖回到前一日，向右拖继续进入次日'
            : '拖动游标调整时刻，拖过零点自动切换日期';
        node.title = hint;
        node.setAttribute('aria-label', hint);
      }
      if (bubble) {
        if (drag) {
          const held = handles[0];
          const local = iso(timeMs);
          const bubbleU = Math.max(0.09, Math.min(0.91, held.u));
          bubble.hidden = false;
          bubble.textContent = `${local.slice(5, 10)} ${local.slice(11, 16)}`;
          bubble.style.left = `${(bubbleU * 100).toFixed(4)}%`;
          bubble.dataset.dayChanged = String(dateStr !== drag.anchorDate);
        } else {
          bubble.hidden = true;
        }
      }
    }

    function sync(timeMs, dateStr) {
      const secOfDay = (timeMs - midnight(dateStr)) / 1000;
      const handles = computeScrubberHandles(secOfDay, drag);
      if (drag && lastDayStr && dateStr !== lastDayStr) {
        flashDateRollover();
      }
      lastDayStr = dateStr;
      applyHandles(handles, timeMs, dateStr);
    }

    function beginDrag(handleIndex, event) {
      const h = currentHandles[handleIndex];
      if (!h || !rail) return;
      const rect = rail.getBoundingClientRect();
      if (!(rect.width > 0)) return;
      event.preventDefault();
      event.stopPropagation();
      const nowMs = getTime();
      const anchorDate = iso(nowMs).slice(0, 10);
      drag = {
        thumbIndex: handleIndex,
        pointerId: event.pointerId,
        target: event.currentTarget,
        anchorTimeMs: nowMs,
        anchorDate,
        anchorU: h.u,
        heldU: h.u,
        anchorClientX: event.clientX,
        trackWidth: rect.width
      };
      lastDayStr = anchorDate;
      root.dataset.dragging = 'true';
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {
        // Synthetic PointerEvents in tests may not have an active browser pointer ID.
      }
      sync(nowMs, anchorDate);
    }

    function moveDrag(event) {
      if (!drag || event.pointerId !== drag.pointerId) return;
      event.preventDefault();
      const deltaPx = event.clientX - drag.anchorClientX;
      const next = computeDragTimestamp(drag.anchorTimeMs, drag.anchorU, deltaPx, drag.trackWidth);
      drag.heldU = next.heldU;
      setTime(next.timeMs);
    }

    function endDrag(event) {
      if (!drag) return;
      if (event && event.pointerId != null && event.pointerId !== drag.pointerId) return;
      const target = drag.target;
      const pid = drag.pointerId;
      drag = null;
      delete root.dataset.dragging;
      try {
        if (target?.hasPointerCapture?.(pid)) target.releasePointerCapture(pid);
      } catch {}
      const nowMs = getTime();
      sync(nowMs, iso(nowMs).slice(0, 10));
    }

    for (let i = 0; i < thumbs.length; i++) {
      const node = thumbs[i];
      if (!node) continue;
      node.addEventListener('pointerdown', event => {
        if (event.button !== 0 && event.pointerType !== 'touch') return;
        beginDrag(i, event);
      });
      node.addEventListener('pointermove', moveDrag);
      node.addEventListener('pointerup', endDrag);
      node.addEventListener('pointercancel', endDrag);
    }
    window.addEventListener('pointermove', moveDrag);
    window.addEventListener('pointerup', endDrag);
    window.addEventListener('pointercancel', endDrag);
    window.addEventListener('blur', () => endDrag());

    if (rail) {
      rail.addEventListener('pointerdown', event => {
        if (drag || (event.button !== 0 && event.pointerType !== 'touch')) return;
        if (event.target instanceof Element && event.target.closest('.live-thumb')) return;
        const rect = rail.getBoundingClientRect();
        if (!(rect.width > 0)) return;
        const clickU = (event.clientX - rect.left) / rect.width;
        const sec = resolveTrackClick(clickU, rect.width, currentHandles, 28);
        if (sec === null) return;
        event.preventDefault();
        const curDate = iso(getTime()).slice(0, 10);
        setTime(midnight(curDate) + sec * 1000);
      });
    }

    return {
      sync,
      get dragging() { return Boolean(drag); },
      get handles() { return currentHandles.map(h => ({...h})); }
    };
  };
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    SCRUB_DAY_SEC,
    SCRUB_WING_SEC,
    SCRUB_TOTAL_SEC,
    SCRUB_WING_FRAC,
    SCRUB_DAY_FRAC,
    normalizeSecOfDay,
    computeScrubberHandles,
    computeDragTimestamp,
    resolveTrackClick
  };
}
