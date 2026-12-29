'use strict';

const stationCalendarCache = new Map();

function openStationBoard(station, container) {
  const target = container || sidebar;
  const boardWindow = el('section', null, target, 'station-board-inline');
  boardWindow.id = 'station-board';
  boardWindow.setAttribute('aria-label', station.name + '\u5230\u53d1\u65f6\u523b\u8868');
  const host = el('div', null, boardWindow, 'station-live');
  if (!station.hasTimetable) {
    el('p', '\u672c\u7ad9\u5c1a\u672a\u5173\u8054\u672c\u5730\u65f6\u523b\u8868\u3002', host, 'meta');
    return;
  }
  async function load() {
    if (stationCalendarCache.has(station.id)) {
      if (host.isConnected) showStationBoard(host, station, stationCalendarCache.get(station.id));
      return;
    }
    host.textContent = '\u6b63\u5728\u8bfb\u53d6\u65f6\u523b\u8868\u2026';
    try {
      const data = await get('/api/station-calendar/' + encodeURIComponent(station.id));
      stationCalendarCache.set(station.id, data);
      if (host.isConnected) showStationBoard(host, station, data);
    } catch {
      if (!host.isConnected) return;
      host.textContent = '\u65f6\u523b\u8868\u8bfb\u53d6\u5931\u8d25\u3002';
      action(host, '\u91cd\u8bd5', load);
    }
  }
  load();
}

function showStationBoard(host, station, data) {
  const limit = 10;
  const day = 86400000;
  function buildServiceLookup() {
    const h = typeof spaceTime !== 'undefined' ? spaceTime.horizon() : null;
    const extendable = Boolean(h && data.start <= h.windowStartCompact && data.end >= h.horizonCompact);
    const entries = new Map();
    for (const [id, raw] of Object.entries(data.calendars)) {
      const parsed = raw ? raw.split(',').filter(Boolean).sort().map(value =>
        liveTimeline.midnight(value.slice(0,4) + '-' + value.slice(4,6) + '-' + value.slice(6))) : [];
      if (!extendable) {
        entries.set(id, {recorded: parsed, cycleOffsets: null});
        continue;
      }
      const recorded = parsed.filter(ms => ms <= h.horizonMs);
      const cycleOffsets = recorded
        .filter(ms => ms >= h.windowStartMs && ms <= h.horizonMs)
        .map(ms => ms - h.windowStartMs);
      entries.set(id, {recorded, cycleOffsets, horizonMs: h.horizonMs, windowStartMs: h.windowStartMs, cycleMs: h.cycleMs});
    }
    return {ready: Boolean(h), h, extendable, entries};
  }
  let state = buildServiceLookup();
  const visits = station.trains.map(train => ({
    train, ...scheduledStopTimes(train, train.kind === 'terminal')
  }));
  let cachedDate, lastTime;
  host.replaceChildren();
  const heading = el('div', null, host, 'board-clock');
  el('span', '\u5317\u4eac\u65f6\u95f4 \u00b7 \u6309\u65f6\u523b\u8868\u63a8\u6f14', heading);
  const stamp = el('time', null, heading);
  const notice = el('p', null, host, 'meta');

  function lowerBound(length, before) {
    let lo = 0, hi = length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (before(mid)) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  function countdown(seconds) {
    const pad = n => String(n).padStart(2, '0');
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    return (hours ? pad(hours) + ':' : '') + pad(minutes % 60) + ':' + pad(seconds % 60);
  }

  const columns = el('div', null, host, 'board-columns');
  function queue(title, field, style) {
    const column = el('section', null, columns, 'board-column');
    el('h3', title, column);
    const list = el('div', null, column, style);
    let events = [], first, rows = [];

    function prepare(start) {
      events = [];
      first = undefined;
      for (const visit of visits) {
        const offset = visit[field];
        const entry = state.entries.get(visit.train.service);
        if (offset === null || !entry) continue;
        const ms = offset * 1000;
        const bases = entry.recorded;
        const i = lowerBound(bases.length, j => bases[j] + ms < start);
        // Keep today's calls and enough later service dates to fill a sparse board,
        // even after the last train of the day or across several days without service.
        let later = 0;
        for (let j = i; j < bases.length; j++) {
          const base = bases[j], at = base + ms;
          if (at >= start + day && ++later > limit) break;
          events.push({train:visit.train, arrival:visit.arrival, base, at});
        }
        if (later <= limit && entry.cycleOffsets?.length) {
          const firstTarget = Math.max(start - ms, entry.horizonMs + day);
          let cycle = Math.max(1, Math.floor((firstTarget - entry.windowStartMs) / entry.cycleMs));
          while (later <= limit) {
            for (const off of entry.cycleOffsets) {
              const base = entry.windowStartMs + cycle * entry.cycleMs + off;
              if (base < firstTarget) continue;
              const at = base + ms;
              if (at >= start + day && ++later > limit) break;
              events.push({train:visit.train, arrival:visit.arrival, base, at});
            }
            cycle++;
          }
        }
      }
      events.sort((a,b) => a.at-b.at || a.train.number.localeCompare(b.train.number) ||
        a.train.id.localeCompare(b.train.id) || a.train.sequence-b.train.sequence);
      events.length = Math.min(events.length, lowerBound(events.length, i => events[i].at < start + day) + limit);
    }

    function draw(t, date) {
      const index = lowerBound(events.length, i => events[i].at < t);
      if (index !== first) {
        first = index;
        const focused = list.contains(document.activeElement) ? document.activeElement.dataset.event : null;
        list.replaceChildren();
        rows = events.slice(index, index + limit).map(({train, arrival, base, at}) => {
          const row = action(list, '', () => liveTimeline.jump(at), 'board-row');
          row.dataset.event = [train.id, base, train.sequence].join('/');
          const scheduled = liveTimeline.iso(at);
          row.title = '\u8ba1\u5212' + (field === 'arrival' ? '\u5230\u7ad9' : '\u53d1\u8f66') + ' ' +
            scheduled.slice(0,10) + ' ' + scheduled.slice(11,19) + ' \u00b7 \u70b9\u51fb\u8df3\u5230\u6b64\u523b';
          const titleEl = el('span', null, row);
          el('strong', train.number, titleEl);
          if (field === 'departure') {
            const label = train.kind === 'origin' ? '\u672c\u7ad9\u59cb\u53d1' : '\u7ecf\u505c';
            el('span', label, titleEl, 'board-call-kind');
          }
          const timer = el('time', null, row, 'board-countdown');
          const clockText = ms => {
            const iso = liveTimeline.iso(ms);
            return (iso.slice(0,10) === date ? '' : iso.slice(5,10) + ' ') + iso.slice(11,16);
          };
          const times = field === 'departure' && arrival !== null ? clockText(base+arrival*1000) + ' \u5230 \u00b7 ' : '';
          el('span', times + clockText(at) + (field === 'arrival' ? ' \u5230' : ' \u5f00'), row, 'board-scheduled');
          timer.title = field === 'arrival' ? '\u8ddd\u5230\u8fbe' : '\u8ddd\u51fa\u53d1';
          const serviceDay = liveTimeline.iso(base).slice(0,10);
          el('small', train.origin + ' \u2192 ' + train.destination +
            (serviceDay === date ? '' : ' \u00b7 ' + serviceDay.slice(5) + ' \u59cb\u53d1'), row);
          if (focused === row.dataset.event) row.focus({preventScroll:true});
          return {timer,at};
        });
        if (!rows.length) el('p', '\u5df2\u6536\u5f55\u65f6\u523b\u4e2d\u6ca1\u6709\u540e\u7eed' + (field === 'arrival' ? '\u5230\u7ad9' : '\u53d1\u8f66') + '\u3002', list, 'meta');
      }
      for (const {timer,at} of rows) {
        const seconds = Math.ceil((at-t)/1000);
        timer.textContent = countdown(seconds);
        timer.classList.toggle('imminent', seconds < 60);
      }
    }
    return {prepare,draw};
  }
  const boards = [queue('\u5373\u5c06\u5230\u8fbe', 'arrival', 'board-arrivals'), queue('\u5373\u5c06\u51fa\u53d1', 'departure', 'board-departures')];
  liveTimeline.attachBoard(host, (t,date) => {
    if (!state.ready && typeof spaceTime !== 'undefined' && spaceTime.horizon()) {
      state = buildServiceLookup();
      cachedDate = null;
      lastTime = null;
    }
    if (lastTime === t && cachedDate === date) return;
    lastTime = t;
    if (cachedDate !== date) {
      cachedDate = date;
      boards.forEach(board => board.prepare(liveTimeline.midnight(date)));
      const compact = date.replaceAll('-', '');
      if (state.extendable && compact > state.h.horizonCompact) {
        notice.hidden = false;
        notice.textContent = '\u5f53\u524d\u65e5\u671f\u8d85\u51fa\u5feb\u7167\u622a\u6b62\u65e5\uff0c\u6309\u672b\u671f 28 \u5929\u56fe\u5b9a\u5468\u671f\u63a8\u6f14\u3002';
      } else {
        const endBound = state.extendable ? state.h.horizonCompact : data.end;
        notice.hidden = compact >= data.start && compact <= endBound;
        notice.textContent = notice.hidden ? '' : '\u5f53\u524d\u65e5\u671f\u5728\u5feb\u7167\u8986\u76d6\u8303\u56f4\u5916\uff0c\u4ec5\u5c55\u793a\u5df2\u6536\u5f55\u73ed\u6b21\u3002';
      }
    }
    stamp.textContent = date + ' ' + liveTimeline.iso(t).slice(11,19);
    boards.forEach(board => board.draw(t,date));
  });
}
