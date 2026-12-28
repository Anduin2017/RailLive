'use strict';

// 30-hour cyclic dual-thumb timeline scrubber with selected-train chapter band,
// stop keyframe dots (spanning +/-3h wings), magnetic drag snapping, and prev/next stop jump:
//   [-3h yesterday wing (0%..10%)] + [24h today main (10%..90%)] + [+3h tomorrow wing (90%..100%)]
// Pure geometry helpers are exported via module.exports for Node unit testing.

const SCRUB_DAY_SEC = 86400;
const SCRUB_WING_SEC = 3 * 3600;
const SCRUB_TOTAL_SEC = SCRUB_DAY_SEC + 2 * SCRUB_WING_SEC; // 108000s (30h)
const SCRUB_WING_FRAC = SCRUB_WING_SEC / SCRUB_TOTAL_SEC; // 0.10
const SCRUB_DAY_FRAC = SCRUB_DAY_SEC / SCRUB_TOTAL_SEC;   // 0.80
const SCRUB_BEIJING_OFFSET_MS = 8 * 3600 * 1000;
const SCRUB_SNAP_RADIUS_PX = 7;

function clampUnit(value) {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

function normalizeSecOfDay(sec) {
  if (!Number.isFinite(sec)) return 0;
  return ((sec % SCRUB_DAY_SEC) + SCRUB_DAY_SEC) % SCRUB_DAY_SEC;
}

function defaultBeijingIso(ms) {
  return new Date(ms + SCRUB_BEIJING_OFFSET_MS).toISOString();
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

// Active rail frame midnight: locked to the grabbed handle's coordinate frame during drag so
// chapter bands & stop dots stay rock-solid when dragging across midnight into either +/-3h wing.
function scrubberFrameMidnightMs(dateMidnightMs, dragState = null) {
  if (dragState && Number.isFinite(dragState.anchorTimeMs) && Number.isFinite(dragState.anchorU)) {
    const winStartMs = dragState.anchorTimeMs - dragState.anchorU * SCRUB_TOTAL_SEC * 1000;
    return Math.round((winStartMs + SCRUB_WING_SEC * 1000) / 1000) * 1000;
  }
  return dateMidnightMs;
}

// Expand a selected run's stop list into absolute epoch timestamps (supports multi-day trains).
function expandRunStops(run, stops) {
  if (!run || !Number.isFinite(run.serviceMidnight) || !Array.isArray(stops) || !stops.length) {
    return [];
  }
  const expanded = [];
  const lastIdx = stops.length - 1;
  for (let i = 0; i < stops.length; i++) {
    const stop = stops[i];
    if (!stop) continue;
    const arrSec = Number.isFinite(stop.arrival) ? stop.arrival : null;
    const depSec = Number.isFinite(stop.departure) ? stop.departure : null;
    if (arrSec === null && depSec === null) continue;
    const kind = i === 0 ? 'origin' : i === lastIdx ? 'terminal' : 'stop';
    const snapSec = kind === 'origin' ? (depSec ?? arrSec) : (arrSec ?? depSec);
    expanded.push({
      index: i,
      name: stop.name || '',
      kind,
      arrMs: arrSec === null ? null : run.serviceMidnight + arrSec * 1000,
      depMs: depSec === null ? null : run.serviceMidnight + depSec * 1000,
      snapMs: run.serviceMidnight + snapSec * 1000
    });
  }
  return expanded;
}

// Format a stop keyframe label for drag bubble / tooltips.
function formatStopKeyframeLabel(kf, isoFn = defaultBeijingIso, anchorDate = null) {
  if (!kf) return '';
  const snapIso = isoFn(kf.snapMs);
  const datePart = anchorDate && snapIso.slice(0, 10) !== anchorDate ? `${snapIso.slice(5, 10)} ` : '';
  const arrHHMM = kf.arrMs !== null ? isoFn(kf.arrMs).slice(11, 16) : null;
  const depHHMM = kf.depMs !== null ? isoFn(kf.depMs).slice(11, 16) : null;
  const snapHHMM = snapIso.slice(11, 16);
  if (kf.kind === 'origin') {
    return `${datePart}${kf.name} · ${depHHMM || snapHHMM} 始发`;
  }
  if (kf.kind === 'terminal') {
    return `${datePart}${kf.name} · ${arrHHMM || snapHHMM} 终到`;
  }
  if (arrHHMM && depHHMM && arrHHMM !== depHHMM) {
    return `${datePart}${kf.name} · ${arrHHMM} 到 / ${depHHMM} 开`;
  }
  return `${datePart}${kf.name} · ${snapHHMM}`;
}

// Project a selected run's journey chapter span and stop keyframes onto the 30h visible window
// [dayMidnightMs - 3h, dayMidnightMs + 27h]. Multi-day runs span seamlessly across +/-3h wings.
function buildTripKeyframeOverlay(run, stops, dayMidnightMs, isoFn = defaultBeijingIso) {
  if (!run || !Number.isFinite(dayMidnightMs) || !Number.isFinite(run.start) || !Number.isFinite(run.end)) {
    return {band: null, keyframes: []};
  }
  const totalMs = SCRUB_TOTAL_SEC * 1000;
  const winStartMs = dayMidnightMs - SCRUB_WING_SEC * 1000;
  const winEndMs = winStartMs + totalMs;

  let band = null;
  if (run.end >= winStartMs && run.start <= winEndMs) {
    const startU = clampUnit((run.start - winStartMs) / totalMs);
    const endU = clampUnit((run.end - winStartMs) / totalMs);
    band = {
      startU,
      endU,
      continuesLeft: run.start < winStartMs,
      continuesRight: run.end > winEndMs
    };
  }

  const expanded = expandRunStops(run, stops);
  const keyframes = [];
  for (const s of expanded) {
    if (s.snapMs < winStartMs || s.snapMs > winEndMs) continue;
    const u = clampUnit((s.snapMs - winStartMs) / totalMs);
    const wing = u < SCRUB_WING_FRAC ? 'left' : u > 1 - SCRUB_WING_FRAC ? 'right' : null;
    keyframes.push({
      ...s,
      u,
      wing,
      label: formatStopKeyframeLabel(s, isoFn)
    });
  }
  return {band, keyframes};
}

// Gently snap a dragged handle onto nearby stop keyframes with neighbor-gap capping
// so dense stops never trap the pointer and holding Shift disables snapping for fine scrub.
function applyMagneticKeyframeSnap(rawTimeMs, rawU, keyframes, trackWidthPx, options = {}) {
  const bypass = Boolean(options.bypass);
  const snapRadiusPx = Number.isFinite(options.snapRadiusPx) ? options.snapRadiusPx : SCRUB_SNAP_RADIUS_PX;
  if (bypass || !Array.isArray(keyframes) || !keyframes.length || !(trackWidthPx > 0) || !(snapRadiusPx > 0)) {
    return {snapped: false, timeMs: rawTimeMs, heldU: rawU, keyframe: null};
  }
  let best = null;
  let bestDistPx = Infinity;
  for (let i = 0; i < keyframes.length; i++) {
    const kf = keyframes[i];
    const distPx = Math.abs(rawU - kf.u) * trackWidthPx;
    if (distPx >= bestDistPx) continue;
    let capPx = snapRadiusPx;
    if (i > 0) {
      const gapPrev = Math.abs(kf.u - keyframes[i - 1].u) * trackWidthPx;
      if (gapPrev > 0) capPx = Math.min(capPx, gapPrev * 0.38);
    }
    if (i + 1 < keyframes.length) {
      const gapNext = Math.abs(keyframes[i + 1].u - kf.u) * trackWidthPx;
      if (gapNext > 0) capPx = Math.min(capPx, gapNext * 0.38);
    }
    if (distPx <= capPx) {
      best = kf;
      bestDistPx = distPx;
    }
  }
  if (!best) {
    return {snapped: false, timeMs: rawTimeMs, heldU: rawU, keyframe: null};
  }
  return {snapped: true, timeMs: best.snapMs, heldU: best.u, keyframe: best};
}

// Find the previous (-1) or next (+1) scheduled stop across the entire multi-day run.
function findAdjacentStopKeyframe(currentMs, run, stops, stepDir, toleranceMs = 3000) {
  if (!Number.isFinite(currentMs) || (stepDir !== -1 && stepDir !== 1)) return null;
  const expanded = expandRunStops(run, stops);
  if (!expanded.length) return null;
  const tol = Math.max(0, Number.isFinite(toleranceMs) ? toleranceMs : 3000);
  if (stepDir > 0) {
    for (let i = 0; i < expanded.length; i++) {
      if (expanded[i].snapMs > currentMs + tol) return expanded[i];
    }
    return null;
  }
  for (let i = expanded.length - 1; i >= 0; i--) {
    if (expanded[i].snapMs < currentMs - tol) return expanded[i];
  }
  return null;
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
    const tripBar = opts.tripBar || null;
    const prevStopBtn = opts.prevStopBtn || null;
    const nextStopBtn = opts.nextStopBtn || null;
    const getTime = opts.getTime;
    const setTime = opts.setTime;
    const getStepToleranceMs = opts.getStepToleranceMs || (() => 3000);
    const onTripStep = opts.onTripStep || null;
    const onDragStart = opts.onDragStart || null;
    const iso = opts.iso;
    const midnight = opts.midnight;

    if (!root) {
      return {
        sync() {},
        setTripRun() {},
        stepStop() { return null; },
        get dragging() { return false; },
        get handles() { return []; },
        get overlay() { return {band: null, keyframes: []}; }
      };
    }

    const rail = root.querySelector('.live-scrubber-rail');
    const thumbA = root.querySelector('[data-thumb="0"]');
    const thumbB = root.querySelector('[data-thumb="1"]');
    const bubble = root.querySelector('.live-scrub-bubble');
    const tripBandEl = root.querySelector('.live-trip-band');
    const stopLayerEl = root.querySelector('.live-stop-layer');
    const tripSummaryEl = tripBar ? tripBar.querySelector('.live-trip-summary') : null;
    const thumbs = [thumbA, thumbB];

    let drag = null;
    let lastDayStr = '';
    let rollTimer = null;
    let flashBubbleTimer = null;
    let flashBubble = null;
    let currentHandles = [];
    let currentTrip = null;
    let currentOverlay = {band: null, keyframes: []};
    let currentOverlaySig = '';
    let lastSnappedIndex = null;
    let lastBarSig = '';
    const dotNodes = new Map();

    function flashDateRollover() {
      if (!dateInput) return;
      dateInput.classList.remove('date-rolled');
      void dateInput.offsetWidth;
      dateInput.classList.add('date-rolled');
      clearTimeout(rollTimer);
      rollTimer = setTimeout(() => dateInput.classList.remove('date-rolled'), 520);
    }

    function clearFlashBubble() {
      clearTimeout(flashBubbleTimer);
      flashBubbleTimer = null;
      flashBubble = null;
    }

    function positionBubble(targetU, text, {dayChanged = false, snapped = false} = {}) {
      if (!bubble) return;
      bubble.hidden = false;
      bubble.textContent = text;
      bubble.dataset.dayChanged = String(Boolean(dayChanged));
      bubble.dataset.snapped = String(Boolean(snapped));
      const railW = rail ? rail.clientWidth : 0;
      const halfFrac = railW > 0
        ? Math.min(0.48, (bubble.offsetWidth / 2 + 4) / railW)
        : 0.12;
      const bubbleU = Math.max(halfFrac, Math.min(1 - halfFrac, targetU));
      bubble.style.left = `${(bubbleU * 100).toFixed(4)}%`;
    }

    function setHighlightedStop(stopIndex) {
      if (stopIndex === lastSnappedIndex) return;
      if (lastSnappedIndex !== null) {
        const prev = dotNodes.get(lastSnappedIndex);
        if (prev) prev.classList.remove('is-snapped');
      }
      lastSnappedIndex = stopIndex;
      if (stopIndex !== null) {
        const next = dotNodes.get(stopIndex);
        if (next) next.classList.add('is-snapped');
      }
    }

    function renderTripOverlay(frameMidnightMs) {
      const sig = currentTrip ? `${currentTrip.key}@${frameMidnightMs}` : '';
      if (sig === currentOverlaySig) return;
      currentOverlaySig = sig;
      lastSnappedIndex = null;
      dotNodes.clear();

      if (!currentTrip) {
        currentOverlay = {band: null, keyframes: []};
        if (tripBandEl) tripBandEl.hidden = true;
        if (stopLayerEl) stopLayerEl.replaceChildren();
        return;
      }

      currentOverlay = buildTripKeyframeOverlay(currentTrip.run, currentTrip.stops, frameMidnightMs, iso);
      if (tripBandEl) {
        if (currentOverlay.band) {
          const {startU, endU, continuesLeft, continuesRight} = currentOverlay.band;
          tripBandEl.hidden = false;
          tripBandEl.style.left = `${(startU * 100).toFixed(4)}%`;
          tripBandEl.style.width = `${Math.max(0.25, (endU - startU) * 100).toFixed(4)}%`;
          tripBandEl.dataset.continuesLeft = String(Boolean(continuesLeft));
          tripBandEl.dataset.continuesRight = String(Boolean(continuesRight));
        } else {
          tripBandEl.hidden = true;
        }
      }
      if (stopLayerEl) {
        const frag = document.createDocumentFragment();
        for (const kf of currentOverlay.keyframes) {
          const dot = document.createElement('button');
          dot.type = 'button';
          dot.className = 'live-stop-dot';
          dot.style.left = `${(kf.u * 100).toFixed(4)}%`;
          dot.dataset.stopIndex = String(kf.index);
          dot.dataset.stopKind = kf.kind;
          dot.dataset.wing = kf.wing || '';
          dot.tabIndex = -1;
          dot.title = kf.wing
            ? `${kf.label}（拖动游标或使用上/下一站前往）`
            : `${kf.label}（点击跳转）`;
          dot.setAttribute('aria-label', kf.label);
          if (!kf.wing) {
            dot.addEventListener('pointerdown', event => {
              if (drag || (event.button !== 0 && event.pointerType !== 'touch')) return;
              event.preventDefault();
              event.stopPropagation();
              jumpToKeyframe(kf, false);
            });
          }
          dotNodes.set(kf.index, dot);
          frag.appendChild(dot);
        }
        stopLayerEl.replaceChildren(frag);
      }
    }

    function updateTripBar(timeMs) {
      if (!tripBar) return;
      if (!currentTrip) {
        if (!tripBar.hidden) {
          tripBar.hidden = true;
          lastBarSig = '';
        }
        return;
      }
      const tolMs = getStepToleranceMs();
      const prevKf = findAdjacentStopKeyframe(timeMs, currentTrip.run, currentTrip.stops, -1, tolMs);
      const nextKf = findAdjacentStopKeyframe(timeMs, currentTrip.run, currentTrip.stops, 1, tolMs);
      const expanded = currentTrip.expanded;
      const totalStops = expanded.length;
      let statusText = '';
      if (timeMs < currentTrip.run.start) {
        const origin = expanded[0];
        statusText = origin ? `${iso(origin.snapMs).slice(11, 16)} ${origin.name}始发` : '待发';
      } else if (timeMs >= currentTrip.run.end) {
        const term = expanded[totalStops - 1];
        statusText = term ? `已终到${term.name}` : '已终到';
      } else {
        const parked = expanded.find(s => s.arrMs !== null && s.depMs !== null && s.arrMs <= timeMs && timeMs < s.depMs);
        if (parked) {
          statusText = `停靠 ${parked.name} · ${iso(parked.depMs).slice(11, 16)} 开`;
        } else if (nextKf) {
          statusText = `下站 ${nextKf.name} · ${iso(nextKf.snapMs).slice(11, 16)}`;
        } else {
          statusText = `${totalStops} 站`;
        }
      }
      const barSig = `${currentTrip.label}|${totalStops}|${statusText}|${prevKf?.index ?? ''}|${nextKf?.index ?? ''}`;
      if (barSig === lastBarSig && !tripBar.hidden) return;
      lastBarSig = barSig;
      tripBar.hidden = false;
      if (tripSummaryEl) {
        tripSummaryEl.textContent = `${currentTrip.label} · ${totalStops} 站 · ${statusText}`;
      }
      if (prevStopBtn) {
        prevStopBtn.disabled = !prevKf;
        const prevTitle = prevKf ? `跳至上一站：${formatStopKeyframeLabel(prevKf, iso)}` : '已是始发站';
        prevStopBtn.title = prevTitle;
        prevStopBtn.setAttribute('aria-label', prevTitle);
      }
      if (nextStopBtn) {
        nextStopBtn.disabled = !nextKf;
        const nextTitle = nextKf ? `跳至下一站：${formatStopKeyframeLabel(nextKf, iso)}` : '已是终到站';
        nextStopBtn.title = nextTitle;
        nextStopBtn.setAttribute('aria-label', nextTitle);
      }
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
          const dayChanged = dateStr !== drag.anchorDate;
          if (drag.snappedKeyframe) {
            setHighlightedStop(drag.snappedKeyframe.index);
            positionBubble(
              held.u,
              formatStopKeyframeLabel(drag.snappedKeyframe, iso, drag.anchorDate),
              {dayChanged, snapped: true}
            );
          } else {
            setHighlightedStop(null);
            const local = iso(timeMs);
            positionBubble(
              held.u,
              `${local.slice(5, 10)} ${local.slice(11, 16)}`,
              {dayChanged, snapped: false}
            );
          }
        } else if (flashBubble && Math.abs(timeMs - flashBubble.targetMs) <= 60000) {
          const primary = handles[0];
          setHighlightedStop(flashBubble.stopIndex);
          positionBubble(primary ? primary.u : 0.5, flashBubble.text, {
            dayChanged: flashBubble.dayChanged,
            snapped: true
          });
        } else {
          if (flashBubble) clearFlashBubble();
          setHighlightedStop(null);
          bubble.hidden = true;
          bubble.dataset.snapped = 'false';
        }
      }
    }

    function jumpToKeyframe(kf, fromStepButton) {
      if (!kf || !currentTrip) return null;
      const beforeDate = iso(getTime()).slice(0, 10);
      const afterDate = iso(kf.snapMs).slice(0, 10);
      const dayChanged = beforeDate !== afterDate;
      if (onTripStep) onTripStep(currentTrip.run, kf);
      clearFlashBubble();
      flashBubble = {
        stopIndex: kf.index,
        targetMs: kf.snapMs,
        text: formatStopKeyframeLabel(kf, iso, fromStepButton ? beforeDate : null),
        dayChanged
      };
      setTime(kf.snapMs);
      if (dayChanged) flashDateRollover();
      flashBubbleTimer = setTimeout(() => {
        flashBubble = null;
        flashBubbleTimer = null;
        if (!drag) {
          const nowMs = getTime();
          sync(nowMs, iso(nowMs).slice(0, 10));
        }
      }, 1150);
      return kf;
    }

    function stepStop(stepDir) {
      if (!currentTrip) return null;
      const nowMs = getTime();
      const target = findAdjacentStopKeyframe(nowMs, currentTrip.run, currentTrip.stops, stepDir, getStepToleranceMs());
      if (!target) return null;
      return jumpToKeyframe(target, true);
    }

    function setTripRun(tripPayload) {
      if (!tripPayload || !tripPayload.run) {
        if (!currentTrip) return;
        currentTrip = null;
        clearFlashBubble();
        renderTripOverlay(0);
        updateTripBar(0);
        return;
      }
      const nextKey = tripPayload.run.key || `${tripPayload.label}:${tripPayload.run.serviceDate}`;
      if (currentTrip && currentTrip.key === nextKey && currentTrip.label === tripPayload.label) {
        return;
      }
      currentTrip = {
        key: nextKey,
        label: tripPayload.label || '',
        run: tripPayload.run,
        stops: tripPayload.stops || [],
        expanded: expandRunStops(tripPayload.run, tripPayload.stops || [])
      };
      currentOverlaySig = '';
      lastBarSig = '';
    }

    function sync(timeMs, dateStr) {
      const dateMidnightMs = midnight(dateStr);
      const secOfDay = (timeMs - dateMidnightMs) / 1000;
      const frameMidnightMs = scrubberFrameMidnightMs(dateMidnightMs, drag);
      renderTripOverlay(frameMidnightMs);
      const handles = computeScrubberHandles(secOfDay, drag);
      if (drag && lastDayStr && dateStr !== lastDayStr) {
        flashDateRollover();
      }
      lastDayStr = dateStr;
      applyHandles(handles, timeMs, dateStr);
      updateTripBar(timeMs);
    }

    function beginDrag(handleIndex, event) {
      const h = currentHandles[handleIndex];
      if (!h || !rail) return;
      const rect = rail.getBoundingClientRect();
      if (!(rect.width > 0)) return;
      event.preventDefault();
      event.stopPropagation();
      clearFlashBubble();
      const nowMs = getTime();
      const anchorDate = iso(nowMs).slice(0, 10);
      if (onDragStart && currentTrip) onDragStart(currentTrip.run);
      drag = {
        thumbIndex: handleIndex,
        pointerId: event.pointerId,
        target: event.currentTarget,
        anchorTimeMs: nowMs,
        anchorDate,
        anchorU: h.u,
        heldU: h.u,
        anchorClientX: event.clientX,
        trackWidth: rect.width,
        snappedKeyframe: null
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
      const raw = computeDragTimestamp(drag.anchorTimeMs, drag.anchorU, deltaPx, drag.trackWidth);
      const frameMidnightMs = scrubberFrameMidnightMs(midnight(drag.anchorDate), drag);
      renderTripOverlay(frameMidnightMs);
      const snapped = applyMagneticKeyframeSnap(
        raw.timeMs,
        raw.heldU,
        currentOverlay.keyframes,
        drag.trackWidth,
        {bypass: Boolean(event.shiftKey), snapRadiusPx: SCRUB_SNAP_RADIUS_PX}
      );
      drag.heldU = snapped.heldU;
      drag.snappedKeyframe = snapped.snapped ? snapped.keyframe : null;
      setTime(snapped.timeMs);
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

    if (prevStopBtn) {
      prevStopBtn.addEventListener('click', () => stepStop(-1));
    }
    if (nextStopBtn) {
      nextStopBtn.addEventListener('click', () => stepStop(1));
    }

    if (rail) {
      rail.addEventListener('pointerdown', event => {
        if (drag || (event.button !== 0 && event.pointerType !== 'touch')) return;
        if (event.target instanceof Element && event.target.closest('.live-thumb, .live-stop-dot')) return;
        const rect = rail.getBoundingClientRect();
        if (!(rect.width > 0)) return;
        const clickU = (event.clientX - rect.left) / rect.width;
        const sec = resolveTrackClick(clickU, rect.width, currentHandles, 28);
        if (sec === null) return;
        event.preventDefault();
        clearFlashBubble();
        const curDate = iso(getTime()).slice(0, 10);
        setTime(midnight(curDate) + sec * 1000);
      });
    }

    return {
      sync,
      setTripRun,
      stepStop,
      get dragging() { return Boolean(drag); },
      get handles() { return currentHandles.map(h => ({...h})); },
      get overlay() {
        return {
          band: currentOverlay.band ? {...currentOverlay.band} : null,
          keyframes: currentOverlay.keyframes.map(kf => ({...kf}))
        };
      }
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
    SCRUB_SNAP_RADIUS_PX,
    normalizeSecOfDay,
    computeScrubberHandles,
    computeDragTimestamp,
    scrubberFrameMidnightMs,
    expandRunStops,
    formatStopKeyframeLabel,
    buildTripKeyframeOverlay,
    applyMagneticKeyframeSnap,
    findAdjacentStopKeyframe,
    resolveTrackClick
  };
}
