'use strict';

// Mobile bottom-sheet gesture & spring controller.
// Pure decision helpers are exported via module.exports for Node unit testing.

const SHEET_TAP_SLOP_PX = 6;
const SHEET_FLICK_VELOCITY = 420;
const SHEET_FLICK_MIN_PX = 18;

function resistedTravel(distance, threshold) {
  const travel = Math.max(0, distance - SHEET_TAP_SLOP_PX);
  const ramp = Math.min(12, Math.max(0, distance - threshold));
  // Blend the slope from 1/3 to 1 over 12px without jumping in position.
  return travel / 3 + ramp * ramp / 36 + (2 / 3) * Math.max(0, distance - threshold - 12);
}

function resolveSheetTarget({
  delta,
  velocity = 0,
  threshold,
  startY,
  restY,
  height,
  fingerY,
  pastMiddle = 0,
  expanded = false,
  motionTarget = null,
  cancelled = false
}) {
  let target = motionTarget || (expanded ? 'full' : 'half');
  const effectiveThreshold = cancelled ? threshold * 0.6 : threshold;
  const flickDown = velocity >= SHEET_FLICK_VELOCITY && delta >= SHEET_FLICK_MIN_PX;
  const flickUp = velocity <= -SHEET_FLICK_VELOCITY && delta <= -SHEET_FLICK_MIN_PX;

  if (delta >= effectiveThreshold || flickDown) {
    target = 'half';
    // When dragging from the top, reserve a deliberate second stretch below
    // the middle stop. Keep it reachable even on a short screen.
    const available = Math.max(0, height - fingerY - (restY - startY) - threshold);
    const secondGate = Math.min(available * 0.8, Math.max(threshold, available * 0.6));
    if (startY >= restY || pastMiddle > secondGate) target = 'closed';
  }
  if (delta <= -effectiveThreshold || flickUp) target = 'full';
  return target;
}

function shouldResetSheetOnResize({hasMotion, hasActiveDrag}) {
  // Android Chrome collapses/expands its dynamic address bar during vertical pulls,
  // firing window.resize mid-drag. Never abort an active drag and snap back to full screen.
  return Boolean(hasMotion && !hasActiveDrag);
}

function resolveResizeTarget({target = null, expanded = false}) {
  // If resize fires while the post-release spring is already settling toward half/closed,
  // land on the chosen target instead of snapping back to the pre-drag expanded state.
  return target || (expanded ? 'full' : 'half');
}

if (typeof document !== 'undefined') {
  const sheetSidebar = document.querySelector('#sidebar');
  const sheetHandle = document.querySelector('#sheet-handle');
  const sheetPanel = document.querySelector('#panel');
  const mobileSheetQuery = matchMedia('(max-width:680px)');
  let sheetDrag = null;
  let sheetMotion = null;
  let sheetFrame = 0;
  let suppressHandleClick = false;

  function resetSheet(expanded) {
    cancelAnimationFrame(sheetFrame);
    sheetMotion = sheetDrag = null;
    delete sheetSidebar.dataset.moving;
    sheetSidebar.style.removeProperty('--sheet-y');
    sheetSidebar.style.removeProperty('--sheet-clip');
    sheetSidebar.dataset.expanded = String(expanded);
    sheetHandle.setAttribute('aria-expanded', String(expanded));
    sheetHandle.setAttribute('aria-label', expanded ? '收回到半屏' : '展开信息卡');
  }
  window.resetSheet = resetSheet;

  function startSheetMotion() {
    cancelAnimationFrame(sheetFrame);
    if (sheetMotion) return;
    const rect = sheetSidebar.getBoundingClientRect();
    const expanded = sheetSidebar.dataset.expanded === 'true';
    // Measure the actual middle stop with the current viewport and timeline.
    if (expanded) sheetSidebar.dataset.expanded = 'false';
    const half = expanded ? sheetSidebar.getBoundingClientRect() : rect;
    if (expanded) sheetSidebar.dataset.expanded = 'true';
    sheetMotion = {
      y: rect.top,
      rest: half.top,
      bottomGap: innerHeight - half.bottom,
      sideGap: half.left,
      height: innerHeight,
      expanded
    };
  }

  function placeSheet(y) {
    const motion = sheetMotion;
    motion.y = Math.max(0, Math.min(motion.height, y));
    const fraction = motion.rest ? Math.min(1, motion.y / motion.rest) : 0;
    const bottom = Math.max(0, motion.y + motion.bottomGap * fraction - Math.max(0, motion.y - motion.rest));
    sheetSidebar.style.setProperty('--sheet-y', motion.y + 'px');
    sheetSidebar.style.setProperty(
      '--sheet-clip',
      'inset(0 ' + motion.sideGap * fraction + 'px ' + bottom + 'px round ' + 12 * fraction + 'px)'
    );
    sheetSidebar.dataset.moving = 'true';
  }

  function settleSheet(target, velocity = 0) {
    const motion = sheetMotion;
    const end = target === 'closed' ? motion.height : target === 'full' ? 0 : motion.rest;
    const start = motion.y;
    const distance = start - end;
    motion.target = target;
    function finish() {
      if (target === 'closed') closeInfoPanel();
      else resetSheet(target === 'full');
    }
    if (matchMedia('(prefers-reduced-motion: reduce)').matches || Math.abs(distance) < 0.5) {
      finish();
      return;
    }
    // Critically damped spring, evaluated from elapsed time in seconds.
    const started = performance.now();
    const damping = 22;
    const initialSpeed = Math.max(-1800, Math.min(1800, velocity));
    function frame(time) {
      const t = Math.max(0, (time - started) / 1000);
      const offset = (distance + (initialSpeed + damping * distance) * t) * Math.exp(-damping * t);
      if (Math.abs(offset) < 0.5 || t > 0.55) return finish();
      placeSheet(end + offset);
      sheetFrame = requestAnimationFrame(frame);
    }
    sheetFrame = requestAnimationFrame(frame);
  }

  function trackSheet(event) {
    const drag = sheetDrag;
    const delta = event.clientY - drag.finger;
    drag.lastDelta = delta;
    if (Math.abs(delta) > SHEET_TAP_SLOP_PX) drag.moved = true;
    let y = drag.start + Math.sign(delta) * resistedTravel(Math.abs(delta), drag.threshold);
    drag.pastMiddle = 0;
    if (drag.start < sheetMotion.rest && y > sheetMotion.rest) {
      drag.pastMiddle = y - sheetMotion.rest;
      y = sheetMotion.rest + resistedTravel(drag.pastMiddle, drag.threshold);
    }
    const previous = sheetMotion.y;
    if (y !== previous && (drag.moved || sheetSidebar.dataset.moving)) placeSheet(y);
    const elapsed = event.timeStamp - drag.at;
    if (elapsed > 0) {
      drag.velocity = elapsed > 100 ? 0 : 0.4 * drag.velocity + 0.6 * (sheetMotion.y - previous) * 1000 / elapsed;
    }
    drag.at = event.timeStamp;
    return delta;
  }

  function beginDrag(event, captureTarget, fromHandle) {
    if (!mobileSheetQuery.matches || sheetSidebar.dataset.window !== 'info') return;
    if (!event.isPrimary || event.button !== 0) return;
    startSheetMotion();
    try {
      captureTarget.setPointerCapture?.(event.pointerId);
    } catch {
      // Window listeners below guarantee drag continuity even if capture is rejected.
    }
    sheetDrag = {
      id: event.pointerId,
      finger: event.clientY,
      start: sheetMotion.y,
      threshold: Math.max(40, Math.min(68, innerHeight * 0.075)),
      at: event.timeStamp,
      velocity: 0,
      lastDelta: 0,
      pastMiddle: 0,
      moved: false,
      fromHandle
    };
  }

  function releaseSheet(event, cancelled) {
    if (sheetDrag?.id !== event.pointerId) return;
    const drag = sheetDrag;
    const motion = sheetMotion;
    // Preserve last tracked delta even if Android Chrome fires pointercancel/lostpointercapture
    // mid-pull (e.g. top-edge gesture handoff), instead of resetting delta to 0 and snapping back.
    const delta = cancelled ? drag.lastDelta : trackSheet(event);
    sheetDrag = null;

    // A clean finger/mouse tap on the top handle toggles full <-> half directly.
    if (!cancelled && drag.fromHandle && !drag.moved) {
      suppressHandleClick = true;
      setTimeout(() => { suppressHandleClick = false; }, 250);
      settleSheet(motion.expanded ? 'half' : 'full');
      return;
    }

    const target = resolveSheetTarget({
      delta,
      velocity: drag.velocity,
      threshold: drag.threshold,
      startY: drag.start,
      restY: motion.rest,
      height: motion.height,
      fingerY: drag.finger,
      pastMiddle: drag.pastMiddle,
      expanded: motion.expanded,
      motionTarget: motion.target,
      cancelled
    });
    settleSheet(target, drag.velocity);
  }

  sheetHandle.addEventListener('pointerdown', event => beginDrag(event, sheetHandle, true));

  // Also allow dragging down comfortably from the station/train/line heading area on mobile
  // (safely below Android's top-edge gesture zone) without interfering with buttons inside it.
  if (sheetPanel) {
    sheetPanel.addEventListener('pointerdown', event => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (target.closest('button, a, input, select, textarea, summary')) return;
      if (!target.closest('.panel-heading, .station-pinyin')) return;
      beginDrag(event, sheetPanel, false);
    });
  }

  window.addEventListener('pointermove', event => {
    if (sheetDrag?.id === event.pointerId) trackSheet(event);
  });
  window.addEventListener('pointerup', event => releaseSheet(event, false));
  window.addEventListener('pointercancel', event => releaseSheet(event, true));

  sheetHandle.onclick = () => {
    if (suppressHandleClick) {
      suppressHandleClick = false;
      return;
    }
    if (sheetDrag) return;
    startSheetMotion();
    settleSheet(sheetSidebar.dataset.expanded === 'true' ? 'half' : 'full');
  };

  window.addEventListener('resize', () => {
    if (!sheetMotion) return;
    if (shouldResetSheetOnResize({hasMotion: Boolean(sheetMotion), hasActiveDrag: Boolean(sheetDrag)})) {
      const destination = resolveResizeTarget(sheetMotion);
      if (destination === 'closed') closeInfoPanel();
      else resetSheet(destination === 'full');
    } else {
      sheetMotion.height = innerHeight;
    }
  });
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    SHEET_TAP_SLOP_PX,
    SHEET_FLICK_VELOCITY,
    SHEET_FLICK_MIN_PX,
    resistedTravel,
    resolveSheetTarget,
    shouldResetSheetOnResize,
    resolveResizeTarget
  };
}
