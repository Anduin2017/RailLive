'use strict';

const sheetSidebar = document.querySelector('#sidebar');
const sheetHandle = document.querySelector('#sheet-handle');
let sheetDrag, sheetMotion, sheetFrame;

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
    y:rect.top, rest:half.top, bottomGap:innerHeight - half.bottom,
    sideGap:half.left, height:innerHeight, expanded
  };
}

function placeSheet(y) {
  const motion = sheetMotion;
  motion.y = Math.max(0, Math.min(motion.height, y));
  const fraction = motion.rest ? Math.min(1, motion.y / motion.rest) : 0;
  const bottom = Math.max(0, motion.y + motion.bottomGap * fraction - Math.max(0,motion.y-motion.rest));
  sheetSidebar.style.setProperty('--sheet-y', motion.y + 'px');
  sheetSidebar.style.setProperty('--sheet-clip', 'inset(0 ' + motion.sideGap*fraction + 'px ' + bottom + 'px round ' + 12*fraction + 'px)');
  sheetSidebar.dataset.moving = 'true';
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
  if (y !== previous && (Math.abs(delta)>6 || sheetSidebar.dataset.moving)) placeSheet(y);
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
  settleSheet(sheetSidebar.dataset.expanded === 'true' ? 'half' : 'full');
};
window.addEventListener('resize', () => {
  if (sheetMotion) resetSheet(sheetMotion.expanded);
});
