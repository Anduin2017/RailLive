'use strict';

const liveTimeline = (() => {
  const clock = document.querySelector('#live-clock');
  const toggle=document.querySelector('#live-toggle');
  function setClockVisible(visible) {
    clock.hidden=!visible;
    toggle.setAttribute('aria-expanded',String(visible));
  }
  toggle.onclick=()=>setClockVisible(clock.hidden);
  document.querySelector('#live-minimize').onclick=()=>{
    setClockVisible(false);
    toggle.focus({preventScroll:true});
  };
  const liveButton = document.querySelector('#live-now');
  const dateInput = document.querySelector('#live-date');
  const timeInput = document.querySelector('#live-time');
  const slider = document.querySelector('#live-range');
  const scrubberEl = document.querySelector('#live-scrubber');
  const tripBarEl = document.querySelector('#live-trip-bar');
  const prevStopBtn = document.querySelector('#live-stop-prev');
  const nextStopBtn = document.querySelector('#live-stop-next');
  const speedInput = document.querySelector('#live-speed');
  const directionButtons = [...clock.querySelectorAll('[data-rate]')];
  const day = 86400000;
  const beijingOffset = 8 * 3600000;
  let base = Date.now();
  let origin = performance.now();
  let direction = 1;
  let resumeDirection = 1;
  let speed = 1;
  let live = true;
  let card;
  let board;
  let animationFrame, previousFrame, selectedFrame=0, panelSecond, panelUpdated=0;

  // Elapsed monotonic time drives the clock, even after background-tab throttling.
  function now() {
    if (live) return Date.now();
    return base + (performance.now() - origin) * direction * speed;
  }

  function setClock(time, rate, followNow = false) {
    live = followNow;
    liveButton.setAttribute('aria-pressed', String(live));
    base = time;
    origin = performance.now();
    direction = rate;
    if (rate !== 0) resumeDirection = rate;
    render();
    if (typeof gpsLocate !== 'undefined') gpsLocate.onTrainsUpdated();
  }

  function iso(time) {
    return new Date(time + beijingOffset).toISOString();
  }

  function midnight(date) {
    return Date.parse(date + 'T00:00:00+08:00');
  }

  function runStatus(run, t) {
    if (t < run.start) return '\u5f85\u53d1';
    if (t >= run.end) return '\u5df2\u7ec8\u5230';
    return '\u5728\u9014';
  }

  function buildTripSchedule(trip, existingMap = new Map()) {
    const start = timetableSeconds(trip.stops[0]?.departure);
    const end = timetableSeconds(trip.stops.at(-1)?.arrival);
    const valid = start !== null && end !== null && end > start;
    const h = typeof spaceTime !== 'undefined' ? spaceTime.horizon() : null;
    const runMap = existingMap;
    function getOrCreateRun(dateStr, extended) {
      let run = runMap.get(dateStr);
      if (!run) {
        const offset = midnight(dateStr);
        run = {
          key: JSON.stringify([trip.snapshot, trip.number, trip.id, dateStr]),
          serviceDate: dateStr,
          serviceMidnight: offset,
          start: offset + start * 1000,
          end: offset + end * 1000,
          extended
        };
        runMap.set(dateStr, run);
      } else if (run.extended !== extended) {
        run.extended = extended;
      }
      return run;
    }
    const recordedDates = new Set();
    const cycleMidnights = new Set();
    const recordedRuns = [];
    if (valid) {
      for (const compact of trip.dates) {
        const dateStr = compact.slice(0,4) + '-' + compact.slice(4,6) + '-' + compact.slice(6);
        const offset = midnight(dateStr);
        if (h && offset > h.horizonMs) continue;
        recordedDates.add(dateStr);
        if (h && offset >= h.windowStartMs && offset <= h.horizonMs) cycleMidnights.add(offset);
        recordedRuns.push(getOrCreateRun(dateStr, false));
      }
    }
    recordedRuns.sort((a, b) => a.start - b.start);
    const spanDays = valid ? Math.ceil(end / 86400) + 1 : 1;
    let overlapping = recordedRuns.some((run, i) => i > 0 && recordedRuns[i - 1].end > run.start);
    if (!overlapping && valid && h && cycleMidnights.size && end - start > 86400) {
      const sample = [];
      for (let d = -spanDays; d <= h.cycleDays; d++) {
        const ms = h.horizonMs + d * day;
        const dateStr = iso(ms).slice(0, 10);
        const ok = ms <= h.horizonMs ? recordedDates.has(dateStr) : cycleMidnights.has(h.projectMidnight(ms));
        if (ok) sample.push(ms + start * 1000, ms + end * 1000);
      }
      for (let i = 2; i < sample.length; i += 2) {
        if (sample[i - 1] > sample[i]) { overlapping = true; break; }
      }
    }
    function runForDate(dateStr) {
      if (!valid || !dateStr) return null;
      const ms = midnight(dateStr);
      if (!Number.isFinite(ms)) return null;
      if (!h || ms <= h.horizonMs) {
        return recordedDates.has(dateStr) ? getOrCreateRun(dateStr, false) : null;
      }
      return cycleMidnights.has(h.projectMidnight(ms)) ? getOrCreateRun(dateStr, true) : null;
    }
    function runsAround(midnightMs, t) {
      if (!valid) return {today: [], nearest: null};
      const candidates = [];
      const lookahead = h ? h.cycleDays : 1;
      for (let d = -spanDays; d <= lookahead; d++) {
        const dateStr = iso(midnightMs + d * day).slice(0, 10);
        const run = runForDate(dateStr);
        if (run) candidates.push(run);
      }
      const today = candidates.filter(run => run.start < midnightMs + day && run.end > midnightMs);
      const nearest = candidates.find(run => run.start > t)
        || recordedRuns.find(run => run.start > t)
        || recordedRuns.at(-1)
        || null;
      return {today, nearest};
    }
    function runByKey(key) {
      if (!key) return null;
      try {
        const parsed = JSON.parse(key);
        return runForDate(parsed[3]);
      } catch {
        return null;
      }
    }
    return {ready: Boolean(h), runMap, overlapping, runForDate, runsAround, runByKey};
  }

  function pickAutoRun(today, active, overlapping, t) {
    if (today.length === 1) return today[0].key;
    if (active.length === 1) return active[0].key;
    if (!overlapping && today.length) return (today.find(run => t < run.start) || today.at(-1)).key;
    return null;
  }

  function renderRuns(t, date) {
    if (!card || !card.host.isConnected) return;
    if (!card.schedule.ready && typeof spaceTime !== 'undefined' && spaceTime.horizon()) {
      card.schedule = buildTripSchedule(card.trip, card.schedule.runMap);
      if (card.pendingServiceDate && !card.selected) {
        const locked = card.schedule.runForDate(card.pendingServiceDate);
        if (locked) {
          card.selected = locked.key;
          card.pinned = true;
          card.initial = false;
        }
      }
      card.pendingServiceDate = null;
      if (!card.pinned) card.initial = true;
      card.signature = null;
    }
    const {host, cycleNote, trip, schedule} = card;
    const midnightMs = midnight(date);
    const {today, nearest} = schedule.runsAround(midnightMs, t);
    const active = today.filter(run => runStatus(run, t) === '\u5728\u9014');
    const previousSelected = schedule.runByKey(card.selected);
    const dateChanged = card.lastDate !== null && card.lastDate !== date;
    card.lastDate = date;
    if (dateChanged && card.pinned && (!previousSelected || !today.includes(previousSelected))) {
      card.pinned = false;
    }
    if (card.initial || (!card.pinned && (dateChanged || (!previousSelected && !schedule.overlapping && today.length)))) {
      card.selected = pickAutoRun(today, active, schedule.overlapping, t);
      card.initial = false;
    }
    const selected = schedule.runByKey(card.selected);
    if (!selected && card.selected) card.selected = null;
    card.motion.update(selected);
    scrubber.setTripRun(selected ? {
      label: formatTrainNumbers(trip),
      run: selected,
      stops: card.scrubberStops
    } : null);
    if (typeof gpsLocate !== 'undefined') gpsLocate.onSelectionChanged();
    const h = typeof spaceTime !== 'undefined' ? spaceTime.horizon() : null;
    const showCycleNote = Boolean(selected?.extended || (!selected && h && midnightMs > h.horizonMs && today.length));
    cycleNote.hidden = !showCycleNote;
    if (showCycleNote) cycleNote.textContent = '\u5f53\u524d\u65e5\u671f\u8d85\u51fa\u5feb\u7167\u622a\u6b62\u65e5\uff0c\u6309\u672b\u671f 28 \u5929\u56fe\u5b9a\u5468\u671f\u63a8\u6f14\u3002';
    const onCurrentDay = Boolean(selected && today.includes(selected));
    const single = onCurrentDay && (!schedule.overlapping || today.length === 1);
    host.hidden = Boolean(single);
    if (single) { if (host.firstChild) host.replaceChildren(); card.signature = null; return; }
    const visible = selected ? [selected] : today;
    const descriptions = visible.map(run => {
      const state = runStatus(run, t);
      if (state !== '\u5728\u9014') return state;
      const seconds = (t - run.serviceMidnight) / 1000;
      const next = card.calls.find(stop => stop.departure > seconds);
      if (!next) return '\u5728\u9014';
      return next.arrival <= seconds ? '\u5728\u9014 \u00b7 \u505c\u9760' + next.name : '\u5728\u9014 \u00b7 \u4e0b\u4e00\u7ad9' + next.name;
    });
    const signature = JSON.stringify([date, card.selected, visible.map(run => run.key), descriptions, nearest?.key || null]);
    if (signature === card.signature) return;
    card.signature = signature;
    host.replaceChildren();
    el('h3', selected ? '\u6240\u9009\u73ed\u6b21' : '\u9009\u62e9\u59cb\u53d1\u73ed\u6b21', host);
    if (!visible.length) {
      el('p', date + ' \u00b7 \u5feb\u7167\u65e0\u8986\u76d6\u6b64\u65e5\u7684\u73ed\u6b21', host);
      if (nearest) action(host, '\u8df3\u5230 ' + iso(nearest.start).slice(0,10) + ' \u59cb\u53d1', () => setClock(nearest.start, 0));
      return;
    }
    for (const [index, run] of visible.entries()) {
      const daysAgo = Math.round((midnightMs - midnight(iso(run.start).slice(0,10))) / day);
      const relative = ['\u5f53\u65e5', '\u524d\u4e00\u65e5', '\u524d\u4e24\u65e5'][daysAgo];
      const title = formatTrainNumbers(trip) + ' \u00b7 ' + (relative ? relative + '\u59cb\u53d1' : '\u59cb\u53d1\u73ed\u6b21');
      const row = selected ? el('strong', title, host) : action(host, title, () => {
        if (!route.features.length) setRoute(trip);
        card.selected = run.key;
        card.pinned = true;
        render();
      }, 'result');
      const detail = el('small', iso(run.start).slice(0,10) + ' ' + iso(run.start).slice(11,16) +
        ' ' + trip.origin + '\u59cb\u53d1 \u00b7 ' + descriptions[index], selected ? host : row);
      detail.style.display = 'block';
      row.dataset.instance = run.key;
    }
    if (selected) {
      if (t < selected.start || t >= selected.end)
        action(host, '\u8df3\u5230\u59cb\u53d1', () => setClock(selected.start, 0));
      action(host, '\u5207\u6362\u73ed\u6b21', () => {
        card.selected = null;
        card.pinned = false;
        render();
      });
    }
  }

  function renderPanel(t) {
    panelSecond=t;
    panelUpdated=performance.now();
    const local = iso(t);
    const date = local.slice(0,10);
    stationSymbols.setDay(date);
    const time = local.slice(11,19);
    if (document.activeElement !== dateInput) dateInput.value = date;
    if (document.activeElement !== timeInput) timeInput.value = time;
    slider.value = (t - midnight(date)) / 1000;
    slider.setAttribute('aria-valuetext', date + ' ' + time + ' \u5317\u4eac\u65f6\u95f4');
    for (const button of directionButtons) {
      button.setAttribute('aria-pressed', Number(button.dataset.rate) === direction);
    }
    if (board?.host.isConnected) board.update(t, date);
    else board = null;
    renderRuns(t, date);

    if (card && !card.host.isConnected) detachTrip();
    scrubber.sync(t, date);
  }

  // Sample the timetable curve between panel updates. Drop missed frames on
  // slow devices rather than queuing intermediate positions in the map worker.
  function animate(stamp) {
    animationFrame=null;
    if (!direction) return;
    // At a wide zoom and 1\u00d7, even a fast train takes many frames to
    // cross a pixel. Save worker/layout time until a quarter pixel can move.
    const metresPerPixel=map ? 40030228*Math.cos(map.getCenter().lat*Math.PI/180)/(512*2**map.getZoom()) : Infinity;
    const interval=Math.min(120,Math.max(1000/30,250*metresPerPixel/(100*speed)));
    const time=now(), second=Math.floor(time/1000)*1000;
    if (second!==panelSecond && stamp-panelUpdated>=100) renderPanel(second);
    else if (card && stamp-selectedFrame>=1000/60-1) {
      selectedFrame=stamp;
      card.motion.draw(false);
    }
    if (previousFrame==null || stamp-previousFrame>=interval-1) {
      previousFrame=stamp;
      regionLive.tick(time);
    }
    animationFrame=requestAnimationFrame(animate);
  }

  function render() {
    const time=now();
    renderPanel(Math.floor(time/1000)*1000);
    regionLive.tick(time,true);
    if (direction && animationFrame==null) animationFrame=requestAnimationFrame(animate);
  }

  function attachTrip(trip, motionHost, serviceDate) {
    const host = el('div', null, motionHost, 'live-runs');
    const cycleNote = el('p', null, motionHost, 'meta');
    cycleNote.hidden = true;
    const schedule = buildTripSchedule(trip);
    const allStops = trip.stops.map((stop, index) => ({
      name: stop.name, ...scheduledStopTimes(stop, index === trip.stops.length - 1)
    }));
    const calls = allStops.filter(stop => stop.arrival !== null && stop.departure !== null);
    const scrubberStops = allStops.filter(stop => stop.arrival !== null || stop.departure !== null);
    detachTrip();
    const locked = serviceDate ? schedule.runForDate(serviceDate) : null;
    card = {
      trip,
      host,
      cycleNote,
      schedule,
      calls,
      scrubberStops,
      initial: !locked,
      pinned: Boolean(locked),
      pendingServiceDate: !locked && !schedule.ready ? serviceDate || null : null,
      lastDate: null,
      selected: locked?.key ?? null,
      motion: trainMotionView(trip, motionHost, host)
    };
    render();
  }

  function detachTrip() {
    card?.motion.destroy?.();
    card = null;
    scrubber.setTripRun(null);
    if (typeof gpsLocate !== 'undefined') gpsLocate.onSelectionChanged();
  }

  for (const button of directionButtons) {
    button.onclick = () => {
      const rate = Number(button.dataset.rate);
      setClock(now(), rate, live && rate === 1);
    };
  }
  document.addEventListener('keydown', event => {
    if (event.key !== ' ' || event.defaultPrevented || event.isComposing ||
        event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
    const target = event.target;
    if (!(target instanceof Element) || target.isContentEditable || target.closest('dialog')) return;
    const control = target.closest('input, textarea, select, button, a[href], summary, [role="button"], [role="textbox"]');
    if (control && control !== slider && !directionButtons.includes(control) && !control.classList.contains('live-thumb')) return;
    event.preventDefault();
    if (!event.repeat) setClock(now(), direction === 0 ? resumeDirection : 0);
  });
  speedInput.onchange = () => {
    const time = now();
    speed = Number(speedInput.value);
    setClock(time, direction);
  };
  liveButton.onclick = () => {
    speed = 1;
    speedInput.value = '1';
    if (card) {
      card.pinned = false;
      card.initial = true;
    }
    setClock(Date.now(), 1, true);
  };
  for (const input of [dateInput, timeInput]) {
    input.onfocus = () => setClock(now(), 0);
    input.onchange = () => {
      const t = Date.parse(dateInput.value + 'T' + timeInput.value + '+08:00');
      if (Number.isFinite(t)) setClock(t, 0);
    };
    input.onblur = () => requestAnimationFrame(render);
  }
  const scrubber = typeof createTimelineScrubber === 'function'
    ? createTimelineScrubber({
        root: scrubberEl,
        dateInput,
        tripBar: tripBarEl,
        prevStopBtn,
        nextStopBtn,
        getTime: now,
        setTime: nextMs => setClock(nextMs, direction),
        getStepToleranceMs: () => Math.min(15000, Math.max(3000, Math.abs(direction * speed) * 1500)),
        onTripStep: run => {
          if (card && run && card.selected === run.key) card.pinned = true;
        },
        onDragStart: run => {
          if (card && run && card.selected === run.key) card.pinned = true;
        },
        iso,
        midnight
      })
    : {
        sync() {},
        setTripRun() {},
        stepStop() { return null; },
        get dragging() { return false; },
        get handles() { return []; },
        get overlay() { return {band: null, keyframes: []}; }
      };
  // A drag keeps its starting date even if fast playback crosses midnight.
  let dragDate;
  slider.onpointerdown = () => { dragDate = dateInput.value; };
  const endDrag = () => { dragDate = null; };
  window.addEventListener('pointerup', endDrag);
  window.addEventListener('pointercancel', endDrag);
  window.addEventListener('blur', endDrag);
  slider.oninput = () => setClock(midnight(dragDate || dateInput.value) + Number(slider.value) * 1000, direction);
  new ResizeObserver(() => {
    document.body.style.setProperty('--live-height', clock.offsetHeight + 'px');
  }).observe(clock);
  document.addEventListener('DOMContentLoaded', () => {
    render();

  }, {once:true});
  return {
    attachTrip, detachTrip, iso, midnight, time: now,
    get isLive() { return live; },
    get selectedTrain() { return card?.motion?.liveSnapshot?.() || null; },
    get trainCamera() { return card?.motion; },
    refreshPausedMap() { if (!direction) render(); },
    refreshCalendar() { render(); },
    clearTripSelection() {
      if (!card) return;
      detachTrip();
      section('\u5df2\u6e05\u9664\u6240\u9009\u8f66\u6b21');
      render();
    },
    get playbackRate() { return direction*speed; },
    get playing() { return direction !== 0; },
    get scrubberHandles() { return scrubber.handles; },
    get scrubberOverlay() { return scrubber.overlay; },
    stepStop(stepDir) { return scrubber.stepStop(stepDir); },
    jump(time) { setClock(time, 0); },
    playAt(time, playbackSpeed = 1) { speed = playbackSpeed; speedInput.value = String(playbackSpeed); setClock(time, 1); },
    replay(time) { speed = 8; speedInput.value = '8'; setClock(time, 1); },
    attachBoard(host, update) {
      board = {host, update};
      render();
    }
  };
})();
