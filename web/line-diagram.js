'use strict';

// Interactive Canvas & Dialog UI for single-line Time-Distance Running Diagram.
if (typeof document !== 'undefined') {
  window.lineDiagram = (() => {
    const stationCache = new Map();
    const serviceCalendarCache = new Map(); // serviceId -> Set<'YYYYMMDD'>

    let dialog = null;
    let canvas = null;
    let ctx = null;
    let activeLine = null;
    let activeStations = [];
    let currentData = null;
    let loadSeq = 0;
    let loadAbort = false;

    let dateStr = '';
    let dirFilter = 'both'; // 'both' | 'down' | 'up'
    let classFilter = 'all'; // 'all' | 'fast' | 'conv'
    let searchTerm = '';
    let viewStart = 0;
    let viewEnd = 86400;
    let hoveredKey = null;
    let pinnedKey = null;
    let pendingFocusTrip = null;
    let missingFocusNotice = '';
    let dragging = false;
    let dragStartX = 0;
    let dragStartView = 0;
    let dragMoved = false;
    let liveTickTimer = null;
    let switchingSplit = false;

    // Layout metrics shared by draw() and pointer handlers.
    let layout = {width: 900, height: 500, left: 108, right: 16, top: 32, bottom: 16, padY: 12};

    function isDark() {
      return document.documentElement.dataset.theme === 'dark';
    }

    function palette() {
      return isDark() ? {
        bg: '#0f1720',
        plotBg: '#121c26',
        headerBg: '#14202c',
        axisBg: '#131e29',
        border: '#243546',
        hourLine: '#274252',
        halfLine: '#1d3140',
        tenLine: '#172633',
        stationLine: '#213344',
        majorStationLine: '#314c61',
        text: '#d6e5ee',
        muted: '#8299aa',
        nowLine: '#ff5268',
        labelHalo: '#0f1720',
        dimAlpha: 0.14
      } : {
        bg: '#fdfdf9',
        plotBg: '#ffffff',
        headerBg: '#f2f7f3',
        axisBg: '#f7faf7',
        border: '#cfe0d5',
        hourLine: '#a9cdb9',
        halfLine: '#cde3d7',
        tenLine: '#e4f1ea',
        stationLine: '#dbe8df',
        majorStationLine: '#accab8',
        text: '#1c332b',
        muted: '#557063',
        nowLine: '#d62839',
        labelHalo: '#ffffff',
        dimAlpha: 0.15
      };
    }

    function trainColor(tr) {
      return (typeof trainClasses !== 'undefined' && trainClasses[tr.prefix]?.[1]) ||
        (typeof ordinaryTrainColor !== 'undefined' ? ordinaryTrainColor : '#536170');
    }

    function projectServiceDay(targetIso) {
      const horizon = typeof spaceTime !== 'undefined' ? spaceTime.horizon?.() : null;
      return horizon ? horizon.projectDate(targetIso) : targetIso;
    }

    function activeServicesForDate(targetIso) {
      const projected = projectServiceDay(targetIso).replaceAll('-', '');
      const set = new Set();
      for (const [svc, days] of serviceCalendarCache) {
        if (days.has(projected)) set.add(svc);
      }
      return set;
    }

    async function fetchLineData(stations, onProgress) {
      const toFetch = stations.filter(s => !stationCache.has(s.id));
      let done = stations.length - toFetch.length;
      if (onProgress) onProgress(done, stations.length, '正在加载沿线车站时刻表…');
      let cursor = 0;
      async function stationWorker() {
        while (cursor < toFetch.length && !loadAbort) {
          const st = toFetch[cursor++];
          try {
            const rec = await get('/api/station/' + encodeURIComponent(st.id));
            stationCache.set(st.id, rec);
          } catch {
            stationCache.set(st.id, {id: st.id, trains: []});
          }
          done++;
          if (onProgress) onProgress(done, stations.length, '正在加载沿线车站时刻表…');
        }
      }
      if (toFetch.length) {
        await Promise.all(Array.from({length: Math.min(8, toFetch.length)}, () => stationWorker()));
      }
      if (loadAbort) return;

      // Greedy set-cover to load calendar definitions for any unseen service IDs.
      const unseen = new Set();
      const stationServices = new Map();
      for (const st of stations) {
        const rec = stationCache.get(st.id);
        if (!rec?.trains?.length) continue;
        const set = new Set();
        for (const tr of rec.trains) {
          if (tr.service && !serviceCalendarCache.has(tr.service)) {
            unseen.add(tr.service);
            set.add(tr.service);
          }
        }
        if (set.size) stationServices.set(st.id, set);
      }
      const calTargets = [];
      while (unseen.size) {
        let bestId = null, bestCover = 0;
        for (const [sid, sset] of stationServices) {
          let cover = 0;
          for (const svc of sset) if (unseen.has(svc)) cover++;
          if (cover > bestCover) { bestCover = cover; bestId = sid; }
        }
        if (!bestId || bestCover === 0) break;
        calTargets.push(bestId);
        for (const svc of stationServices.get(bestId)) unseen.delete(svc);
        stationServices.delete(bestId);
      }
      if (calTargets.length) {
        if (onProgress) onProgress(stations.length, stations.length, '正在同步开行日历…');
        await Promise.all(calTargets.map(async sid => {
          try {
            const cal = await get('/api/station-calendar/' + encodeURIComponent(sid));
            for (const [svc, csv] of Object.entries(cal?.calendars || {})) {
              serviceCalendarCache.set(svc, new Set(csv ? csv.split(',') : []));
            }
          } catch {}
        }));
      }
    }

    function filteredTrains() {
      if (!currentData) return [];
      const term = searchTerm.trim().toUpperCase();
      return currentData.trains.filter(tr => {
        if (dirFilter === 'down' && tr.dir < 0) return false;
        if (dirFilter === 'up' && tr.dir > 0) return false;
        if (classFilter === 'fast' && !tr.isFast) return false;
        if (classFilter === 'conv' && tr.isFast) return false;
        if (term && !tr.displayNumber.toUpperCase().includes(term)) return false;
        return true;
      });
    }

    function xOfTime(tSec) {
      const plotW = Math.max(1, layout.width - layout.left - layout.right);
      return layout.left + ((tSec - viewStart) / Math.max(1, viewEnd - viewStart)) * plotW;
    }

    function timeOfX(pxX) {
      const plotW = Math.max(1, layout.width - layout.left - layout.right);
      return viewStart + ((pxX - layout.left) / plotW) * (viewEnd - viewStart);
    }

    function yOfKm(km) {
      const plotH = Math.max(1, layout.height - layout.top - layout.bottom - layout.padY * 2);
      const total = currentData?.totalKm || 1;
      return layout.top + layout.padY + (km / total) * plotH;
    }

    function rebuildForCurrentDate(resetDefaultFilter = false) {
      if (!activeStations.length) return;
      const offsetMap = new Map();
      for (const offset of [0, -1, -2]) {
        offsetMap.set(offset, activeServicesForDate(shiftIsoDate(dateStr, offset)));
      }
      currentData = buildDiagramTrains({
        stations: activeStations,
        stationRecords: stationCache,
        activeServicesByOffset: offsetMap,
        dateStr,
        railType: activeLine?.railType || '',
        excludedLegs: activeLine?.diagramExcludedLegs || null
      });
      if (resetDefaultFilter) {
        classFilter = currentData.defaultFilter;
        dirFilter = currentData.stats.down > 0 ? 'down' : currentData.stats.up > 0 ? 'up' : 'both';
      }
      pinnedKey = null;
      hoveredKey = null;
      missingFocusNotice = '';
      if (pendingFocusTrip) {
        const focused = pickDiagramFocusTrain(currentData.trains, pendingFocusTrip, dateStr);
        if (focused) {
          dirFilter = focused.dir > 0 ? 'down' : 'up';
          if ((classFilter === 'fast' && !focused.isFast) || (classFilter === 'conv' && focused.isFast)) {
            classFilter = 'all';
          }
          pinnedKey = focused.key;
          const win = computeFocusZoomWindow(focused);
          viewStart = win.startSec;
          viewEnd = win.endSec;
        } else if (pendingFocusTrip.trainNumber) {
          missingFocusNotice = `当前日期 ${dateStr} 未查到 ${pendingFocusTrip.trainNumber} 在本线的开行记录，可切换顶部日期查看。`;
        }
        pendingFocusTrip = null;
      }
      syncControls();
      renderFooter();
      draw();
    }

    function setZoomWindow(startSec, endSec) {
      const minSpan = 1800;
      let span = Math.max(minSpan, Math.min(86400, endSec - startSec));
      let s = Math.max(0, Math.min(86400 - span, startSec));
      viewStart = Math.round(s);
      viewEnd = Math.round(s + span);
      syncZoomPresetButtons();
      draw();
    }

    function zoomAround(factor, centerTime) {
      const curSpan = viewEnd - viewStart;
      const nextSpan = Math.max(1800, Math.min(86400, curSpan * factor));
      const ratio = (centerTime - viewStart) / Math.max(1, curSpan);
      setZoomWindow(centerTime - ratio * nextSpan, centerTime + (1 - ratio) * nextSpan);
    }

    function syncZoomPresetButtons() {
      if (!dialog) return;
      for (const btn of dialog.querySelectorAll('[data-diag-preset]')) {
        const preset = DIAGRAM_ZOOM_PRESETS.find(p => p.id === btn.dataset.diagPreset);
        const match = preset && Math.abs(viewStart - preset.startSec) < 60 && Math.abs(viewEnd - preset.endSec) < 60;
        btn.setAttribute('aria-pressed', String(Boolean(match)));
      }
    }

    function syncControls() {
      if (!dialog || !currentData) return;
      const stns = currentData.stations;
      const firstName = stns[0]?.name || '起点';
      const lastName = stns[stns.length - 1]?.name || '终点';
      const titleEl = dialog.querySelector('#line-diagram-title');
      if (titleEl) titleEl.textContent = `${activeLine?.name || ''} · 运行图`;
      const metaEl = dialog.querySelector('.diagram-stats');
      const visible = filteredTrains();
      if (metaEl) {
        metaEl.textContent = `${stns.length} 站 · ${Math.round(currentData.totalKm)} km · 显示 ${visible.length}/${currentData.stats.total} 趟`;
      }
      const dateInput = dialog.querySelector('#diagram-date');
      if (dateInput && dateInput.value !== dateStr) dateInput.value = dateStr;

      const downBtn = dialog.querySelector('[data-diag-dir="down"]');
      const upBtn = dialog.querySelector('[data-diag-dir="up"]');
      if (downBtn) downBtn.textContent = `下行 ${firstName}→${lastName}`;
      if (upBtn) upBtn.textContent = `上行 ${lastName}→${firstName}`;
      for (const btn of dialog.querySelectorAll('[data-diag-dir]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.diagDir === dirFilter));
      }
      for (const btn of dialog.querySelectorAll('[data-diag-class]')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.diagClass === classFilter));
      }
      syncZoomPresetButtons();
    }

    function renderFooter() {
      if (!dialog) return;
      const bar = dialog.querySelector('.diagram-inspector');
      if (!bar) return;
      bar.replaceChildren();
      const targetKey = pinnedKey || hoveredKey;
      const train = targetKey && currentData ? currentData.trains.find(t => t.key === targetKey) : null;
      if (!train) {
        el('span', missingFocusNotice || '悬停或点选任意斜线查看停站时刻与越行关系 · 滚轮缩放时间轴 · 拖拽左右平移 · 点顶部标尺同步地图时刻', bar, 'diagram-hint');
        return;
      }
      const leftBox = el('div', null, bar, 'diagram-insp-main');
      const head = el('div', null, leftBox, 'diagram-insp-head');
      const badge = el('span', train.displayNumber, head, 'diagram-badge');
      badge.style.setProperty('--diag-ink', trainColor(train));
      el('strong', `${train.origin || '—'} → ${train.destination || '—'}`, head);
      el('span', `${train.dir > 0 ? '下行' : '上行'} · 本线 ${train.stopCount} 站${train.avgKmh ? ` · 均速 ${train.avgKmh} km/h` : ''}`, head, 'diagram-insp-meta');

      const stopLine = train.stops.map(s => {
        const a = s.arr != null ? formatDiagramClock(s.arr) : '';
        const d = s.dep != null ? formatDiagramClock(s.dep) : '';
        const tText = a && d && a !== d ? `${a}/${d}` : (d || a);
        return `${s.name} ${tText}`;
      }).join(' → ');
      el('div', stopLine, leftBox, 'diagram-insp-stops');

      const acts = el('div', null, bar, 'diagram-insp-actions');
      action(acts, '在地图上跟踪', () => {
        const focusTime = liveTimeline.midnight(dateStr) + Math.round((train.firstTime + train.lastTime) / 2) * 1000;
        dialog.close();
        liveTimeline.playAt(focusTime, 1);
        void showTrip(train.id, train.serviceDate, false, true);
      }, 'diagram-primary-btn');
      action(acts, '跳至该时刻', () => {
        const jumpMs = liveTimeline.midnight(dateStr) + Math.round(train.firstTime) * 1000;
        liveTimeline.jump(jumpMs);
        draw();
      });
      if (pinnedKey) {
        action(acts, '取消锁定', () => {
          pinnedKey = null;
          renderFooter();
          draw();
        });
      }
    }

    function drawOnContext(targetCtx, w, h, opts = {}) {
      const pal = palette();
      const isNarrow = w < 560;
      const left = isNarrow ? 76 : 112;
      const right = 14;
      const top = opts.extraTop ? 32 + opts.extraTop : 30;
      const bottom = 14;
      const padY = 12;
      if (!opts.exportMode) {
        layout = {width: w, height: h, left, right, top, bottom, padY};
      }
      const plotW = Math.max(1, w - left - right);
      const plotH = Math.max(1, h - top - bottom);
      const innerH = Math.max(1, plotH - padY * 2);
      const totalKm = currentData?.totalKm || 1;
      const xAt = t => left + ((t - viewStart) / Math.max(1, viewEnd - viewStart)) * plotW;
      const yAt = km => top + padY + (km / totalKm) * innerH;

      targetCtx.fillStyle = pal.bg;
      targetCtx.fillRect(0, 0, w, h);

      if (opts.titleText) {
        targetCtx.fillStyle = pal.headerBg;
        targetCtx.fillRect(0, 0, w, opts.extraTop);
        targetCtx.fillStyle = pal.text;
        targetCtx.font = 'bold 14px system-ui, -apple-system, sans-serif';
        targetCtx.textBaseline = 'middle';
        targetCtx.textAlign = 'left';
        targetCtx.fillText(opts.titleText, 14, opts.extraTop / 2);
      }

      // Plot background & header/axis strips
      targetCtx.fillStyle = pal.plotBg;
      targetCtx.fillRect(left, top, plotW, plotH);
      targetCtx.fillStyle = pal.headerBg;
      targetCtx.fillRect(0, top - 30, w, 30);
      targetCtx.fillStyle = pal.axisBg;
      targetCtx.fillRect(0, top, left, plotH);

      if (!currentData || !currentData.stations.length) return;

      // 1. Time gridlines (1h / 30m / 10m 十分格)
      const span = viewEnd - viewStart;
      const {major, minor, showTenMin} = chooseTimeStep(span);
      targetCtx.save();
      targetCtx.beginPath();
      targetCtx.rect(left, top, plotW, plotH);
      targetCtx.clip();

      if (showTenMin) {
        const firstMin = Math.ceil(viewStart / minor) * minor;
        targetCtx.strokeStyle = pal.tenLine;
        targetCtx.lineWidth = 1;
        targetCtx.beginPath();
        for (let t = firstMin; t <= viewEnd; t += minor) {
          if (t % 3600 === 0 || t % 1800 === 0) continue;
          const x = Math.round(xAt(t)) + 0.5;
          targetCtx.moveTo(x, top);
          targetCtx.lineTo(x, top + plotH);
        }
        targetCtx.stroke();
      }

      // Half-hour dashed lines when zoomed <= 12h
      if (span <= 43200) {
        const firstHalf = Math.ceil(viewStart / 1800) * 1800;
        targetCtx.strokeStyle = pal.halfLine;
        targetCtx.lineWidth = 1;
        targetCtx.setLineDash([3, 3]);
        targetCtx.beginPath();
        for (let t = firstHalf; t <= viewEnd; t += 1800) {
          if (t % 3600 === 0) continue;
          const x = Math.round(xAt(t)) + 0.5;
          targetCtx.moveTo(x, top);
          targetCtx.lineTo(x, top + plotH);
        }
        targetCtx.stroke();
        targetCtx.setLineDash([]);
      }

      // Hour lines
      const hourStep = span > 64800 ? 3600 : major;
      const firstHour = Math.ceil(viewStart / 3600) * 3600;
      targetCtx.strokeStyle = pal.hourLine;
      targetCtx.lineWidth = 1;
      targetCtx.beginPath();
      for (let t = firstHour; t <= viewEnd; t += 3600) {
        const x = Math.round(xAt(t)) + 0.5;
        targetCtx.moveTo(x, top);
        targetCtx.lineTo(x, top + plotH);
      }
      targetCtx.stroke();

      // 2. Horizontal station guide lines
      const stns = currentData.stations;
      for (let i = 0; i < stns.length; i++) {
        const y = Math.round(yAt(stns[i].km)) + 0.5;
        const isEnd = i === 0 || i === stns.length - 1;
        targetCtx.strokeStyle = isEnd ? pal.majorStationLine : pal.stationLine;
        targetCtx.lineWidth = isEnd ? 1.2 : 1;
        targetCtx.beginPath();
        targetCtx.moveTo(left, y);
        targetCtx.lineTo(left + plotW, y);
        targetCtx.stroke();
      }

      // 3. Train running slash lines + horizontal dwell bars
      const visible = filteredTrains();
      const focusKey = pinnedKey || hoveredKey;
      const focusedTrain = focusKey ? visible.find(t => t.key === focusKey) : null;
      const drawLabels = span <= 21600 || visible.length <= 55;
      const placedLabels = [];

      targetCtx.lineCap = 'round';
      targetCtx.lineJoin = 'round';
      for (const tr of visible) {
        if (focusedTrain && tr === focusedTrain) continue;
        if (tr.lastTime < viewStart || tr.firstTime > viewEnd) continue;
        targetCtx.save();
        targetCtx.globalAlpha = focusedTrain ? pal.dimAlpha : (visible.length > 350 ? 0.72 : 0.88);
        targetCtx.strokeStyle = trainColor(tr);
        let bestSeg = null, bestSegLen = 0;
        for (const seg of tr.segments) {
          if (seg.t1 < viewStart || seg.t0 > viewEnd) continue;
          const x0 = xAt(seg.t0), y0 = yAt(seg.km0);
          const x1 = xAt(seg.t1), y1 = yAt(seg.km1);
          targetCtx.lineWidth = seg.dwell ? 2.4 : (visible.length > 350 ? 1.15 : 1.45);
          targetCtx.beginPath();
          targetCtx.moveTo(x0, y0);
          targetCtx.lineTo(x1, y1);
          targetCtx.stroke();
          if (!seg.dwell) {
            const len = Math.hypot(x1 - x0, y1 - y0);
            if (len > bestSegLen) {
              bestSegLen = len;
              bestSeg = {x0, y0, x1, y1};
            }
          }
        }
        if (drawLabels && !focusedTrain && bestSeg && bestSegLen >= 52 && placedLabels.length < 160) {
          const mx = (bestSeg.x0 + bestSeg.x1) / 2;
          const my = (bestSeg.y0 + bestSeg.y1) / 2;
          if (mx > left + 18 && mx < left + plotW - 18 && my > top + 10 && my < top + plotH - 10) {
            const collides = placedLabels.some(p => Math.abs(p.x - mx) < 38 && Math.abs(p.y - my) < 15);
            if (!collides) {
              placedLabels.push({x: mx, y: my});
              let angle = Math.atan2(bestSeg.y1 - bestSeg.y0, bestSeg.x1 - bestSeg.x0);
              if (angle > Math.PI / 2) angle -= Math.PI;
              if (angle < -Math.PI / 2) angle += Math.PI;
              targetCtx.globalAlpha = 0.95;
              targetCtx.translate(mx, my);
              targetCtx.rotate(angle);
              targetCtx.font = '600 10px system-ui, -apple-system, sans-serif';
              targetCtx.textAlign = 'center';
              targetCtx.textBaseline = 'bottom';
              targetCtx.lineWidth = 3;
              targetCtx.strokeStyle = pal.labelHalo;
              targetCtx.strokeText(tr.number, 0, -2);
              targetCtx.fillStyle = trainColor(tr);
              targetCtx.fillText(tr.number, 0, -2);
            }
          }
        }
        targetCtx.restore();
      }

      // 4. Focused / hovered train bold highlight + stop markers
      if (focusedTrain) {
        targetCtx.save();
        targetCtx.strokeStyle = pal.labelHalo;
        targetCtx.lineWidth = 5.5;
        for (const seg of focusedTrain.segments) {
          targetCtx.beginPath();
          targetCtx.moveTo(xAt(seg.t0), yAt(seg.km0));
          targetCtx.lineTo(xAt(seg.t1), yAt(seg.km1));
          targetCtx.stroke();
        }
        targetCtx.strokeStyle = trainColor(focusedTrain);
        targetCtx.lineWidth = 2.8;
        for (const seg of focusedTrain.segments) {
          targetCtx.beginPath();
          targetCtx.moveTo(xAt(seg.t0), yAt(seg.km0));
          targetCtx.lineTo(xAt(seg.t1), yAt(seg.km1));
          targetCtx.stroke();
        }
        for (const stop of focusedTrain.stops) {
          const tRef = stop.dep != null ? stop.dep : stop.arr;
          const sx = xAt(tRef), sy = yAt(stop.km);
          targetCtx.fillStyle = pal.labelHalo;
          targetCtx.beginPath();
          targetCtx.arc(sx, sy, 4.2, 0, Math.PI * 2);
          targetCtx.fill();
          targetCtx.fillStyle = trainColor(focusedTrain);
          targetCtx.beginPath();
          targetCtx.arc(sx, sy, 2.7, 0, Math.PI * 2);
          targetCtx.fill();
        }
        targetCtx.restore();
      }

      // 5. Live current-time vertical crimson cursor
      const liveMs = liveTimeline.time();
      const liveDate = liveTimeline.iso(liveMs).slice(0, 10);
      let liveX = null;
      if (liveDate === dateStr) {
        const liveSec = (liveMs - liveTimeline.midnight(dateStr)) / 1000;
        if (liveSec >= viewStart && liveSec <= viewEnd) {
          liveX = xAt(liveSec);
          targetCtx.save();
          targetCtx.strokeStyle = pal.nowLine;
          targetCtx.lineWidth = 1.6;
          targetCtx.setLineDash([4, 3]);
          targetCtx.beginPath();
          targetCtx.moveTo(liveX, top);
          targetCtx.lineTo(liveX, top + plotH);
          targetCtx.stroke();
          targetCtx.restore();
        }
      }

      targetCtx.restore(); // end plot clip

      // 6. Top time axis labels
      targetCtx.fillStyle = pal.text;
      targetCtx.font = '600 11px ui-monospace, SFMono-Regular, Menlo, monospace';
      targetCtx.textAlign = 'center';
      targetCtx.textBaseline = 'middle';
      const labelStep = span <= 7200 ? 1800 : span <= 21600 ? 3600 : (isNarrow ? 14400 : hourStep);
      const firstLabel = Math.ceil(viewStart / labelStep) * labelStep;
      for (let t = firstLabel; t <= viewEnd; t += labelStep) {
        const x = xAt(t);
        if (x < left + 16 || x > left + plotW - 14) continue;
        if (liveX != null && Math.abs(x - liveX) < 40) continue;
        targetCtx.fillText(formatDiagramClock(t), x, top - 15);
      }
      if (liveX != null) {
        const liveSec = (liveMs - liveTimeline.midnight(dateStr)) / 1000;
        const tag = formatDiagramClock(liveSec);
        const tw = 40;
        const bx = Math.max(left, Math.min(left + plotW - tw, liveX - tw / 2));
        targetCtx.fillStyle = pal.nowLine;
        targetCtx.fillRect(bx, top - 23, tw, 16);
        targetCtx.fillStyle = '#ffffff';
        targetCtx.font = '700 10px ui-monospace, SFMono-Regular, Menlo, monospace';
        targetCtx.fillText(tag, bx + tw / 2, top - 15);
      }

      // 7. Left Y-axis station names + mileage (collision-free, reserving terminus clearance)
      targetCtx.textBaseline = 'middle';
      targetCtx.textAlign = 'right';
      let lastLabelY = -Infinity;
      const minGap = isNarrow ? 13 : 15;
      const terminusY = yAt(stns[stns.length - 1].km);
      for (let i = 0; i < stns.length; i++) {
        const st = stns[i];
        const y = yAt(st.km);
        const isLast = i === stns.length - 1;
        if (!isLast && (y - lastLabelY < minGap || (i > 0 && terminusY - y < minGap))) continue;
        lastLabelY = y;
        targetCtx.fillStyle = pal.text;
        targetCtx.font = (i === 0 || isLast ? '650 ' : '500 ') + (isNarrow ? '10px' : '11px') + ' system-ui, -apple-system, sans-serif';
        const maxChars = isNarrow ? 5 : 7;
        const nameText = st.name.length > maxChars ? st.name.slice(0, maxChars - 1) + '…' : st.name;
        targetCtx.fillText(nameText, left - (isNarrow ? 6 : 36), y);
        if (!isNarrow) {
          targetCtx.fillStyle = pal.muted;
          targetCtx.font = '10px ui-monospace, SFMono-Regular, Menlo, monospace';
          targetCtx.fillText(Math.round(st.km) + '', left - 6, y);
        }
      }

      // Split-screen mirror crosshair & crossing highlight overlay
      if (!opts.exportMode && typeof lineDiagramMirror !== 'undefined') {
        lineDiagramMirror.drawCrosshair(targetCtx, layout, isDark());
      }

      // Frame hairlines
      targetCtx.strokeStyle = pal.border;
      targetCtx.lineWidth = 1;
      targetCtx.beginPath();
      targetCtx.moveTo(0, top + 0.5);
      targetCtx.lineTo(w, top + 0.5);
      targetCtx.moveTo(left + 0.5, top - 30);
      targetCtx.lineTo(left + 0.5, h);
      targetCtx.stroke();
    }

    function draw() {
      if (!canvas || !ctx || !dialog?.open) return;
      const rect = canvas.getBoundingClientRect();
      if (rect.width < 10 || rect.height < 10) return;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const targetW = Math.round(rect.width * dpr);
      const targetH = Math.round(rect.height * dpr);
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }
      ctx.save();
      ctx.scale(dpr, dpr);
      drawOnContext(ctx, rect.width, rect.height);
      ctx.restore();
    }

    function exportPng() {
      if (!currentData || !activeLine) return;
      const out = document.createElement('canvas');
      const w = 1600, h = 940;
      out.width = w;
      out.height = h;
      const octx = out.getContext('2d');
      const vis = filteredTrains();
      const title = `${activeLine.name} · ${dateStr} 列车运行图（${currentData.stations.length} 站 · ${Math.round(currentData.totalKm)} km · ${vis.length} 趟）· raillive.anduinlab.com`;
      drawOnContext(octx, w, h, {exportMode: true, extraTop: 34, titleText: title});
      const link = document.createElement('a');
      link.download = `raillive-${activeLine.name}-${dateStr}.png`;
      link.href = out.toDataURL('image/png');
      link.click();
    }

    function ensureDialog() {
      if (dialog) return dialog;
      dialog = document.querySelector('#line-diagram-dialog');
      if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = 'line-diagram-dialog';
        dialog.className = 'catalog-dialog line-diagram-dialog';
        dialog.setAttribute('aria-labelledby', 'line-diagram-title');
        document.body.append(dialog);
      }
      dialog.replaceChildren();
      const frame = el('div', null, dialog, 'diagram-frame');

      const header = el('div', null, frame, 'catalog-header diagram-header');
      const title = el('h2', '线路运行图', header);
      title.id = 'line-diagram-title';
      el('span', '', header, 'diagram-stats');

      const dateInput = document.createElement('input');
      dateInput.id = 'diagram-date';
      dateInput.type = 'date';
      dateInput.className = 'diagram-date';
      dateInput.setAttribute('aria-label', '运行图日期');
      dateInput.onchange = () => {
        if (/^\d{4}-\d{2}-\d{2}$/.test(dateInput.value)) {
          dateStr = dateInput.value;
          rebuildForCurrentDate(false);
        }
      };
      header.append(dateInput);

      const headerActions = el('div', null, header, 'diagram-header-actions');
      const splitBtn = action(headerActions, '半屏镜像', () => {
        if (typeof lineDiagramMirror === 'undefined') return;
        const nextSplit = !lineDiagramMirror.isSplit;
        switchingSplit = true;
        if (dialog.open) dialog.close();
        lineDiagramMirror.setSplit(nextSplit, dialog, activeLine, activeStations);
        if (nextSplit) dialog.show();
        else dialog.showModal();
        switchingSplit = false;
        splitBtn.setAttribute('aria-pressed', String(nextSplit));
        const syncChip = dialog.querySelector('#diagram-mirror-sync');
        if (syncChip) syncChip.hidden = !nextSplit;
        draw();
      }, 'diagram-hdr-btn');
      splitBtn.id = 'diagram-split-btn';
      splitBtn.setAttribute('aria-pressed', 'false');
      splitBtn.title = '切换半屏分栏：上方 2m 铁路地图与下方运行图同频联动';
      action(headerActions, '导出 PNG', exportPng, 'diagram-hdr-btn');
      const shareBtn = action(headerActions, '分享', async () => {
        const url = new URL(location.href);
        const openedFromTrip = url.searchParams.has('train') || url.searchParams.has('trip');
        for (const k of ['train', 'trip', 'station', 'q', 'spot']) url.searchParams.delete(k);
        url.searchParams.set('line', activeLine?.name || '');
        url.searchParams.set('diagram', '1');
        url.searchParams.set('date', dateStr);
        let copied = false;
        try {
          await navigator.clipboard?.writeText(url.href);
          copied = Boolean(navigator.clipboard);
        } catch {}
        shareBtn.textContent = copied ? '已复制' : (openedFromTrip ? '复制失败' : '已更新链接');
        if (!openedFromTrip) history.replaceState(null, '', url);
        setTimeout(() => { shareBtn.textContent = '分享'; }, 1600);
      }, 'diagram-hdr-btn');
      const closeBtn = action(header, '×', () => dialog.close(), 'catalog-close');
      closeBtn.setAttribute('aria-label', '关闭运行图');

      const toolbar = el('div', null, frame, 'diagram-toolbar');
      const dirGroup = el('div', null, toolbar, 'diagram-group');
      dirGroup.setAttribute('role', 'group');
      dirGroup.setAttribute('aria-label', '方向筛选');
      for (const [id, label] of [['down', '下行'], ['up', '上行'], ['both', '双向']]) {
        const b = action(dirGroup, label, () => {
          dirFilter = id;
          syncControls();
          renderFooter();
          draw();
        }, 'diagram-chip');
        b.dataset.diagDir = id;
      }

      const clsGroup = el('div', null, toolbar, 'diagram-group');
      clsGroup.setAttribute('role', 'group');
      clsGroup.setAttribute('aria-label', '车种筛选');
      for (const [id, label] of [['all', '全部'], ['fast', '动车组'], ['conv', '普速']]) {
        const b = action(clsGroup, label, () => {
          classFilter = id;
          syncControls();
          renderFooter();
          draw();
        }, 'diagram-chip');
        b.dataset.diagClass = id;
      }

      const presetGroup = el('div', null, toolbar, 'diagram-group');
      presetGroup.setAttribute('role', 'group');
      presetGroup.setAttribute('aria-label', '时段缩放');
      for (const preset of DIAGRAM_ZOOM_PRESETS) {
        const b = action(presetGroup, preset.label, () => setZoomWindow(preset.startSec, preset.endSec), 'diagram-chip');
        b.dataset.diagPreset = preset.id;
      }
      action(presetGroup, '−', () => zoomAround(1.5, (viewStart + viewEnd) / 2), 'diagram-chip diagram-zoom-btn').setAttribute('aria-label', '缩小时间轴');
      action(presetGroup, '+', () => zoomAround(0.65, (viewStart + viewEnd) / 2), 'diagram-chip diagram-zoom-btn').setAttribute('aria-label', '放大时间轴');

      const syncChip = action(toolbar, '悬停同步时刻', () => {
        if (typeof lineDiagramMirror === 'undefined') return;
        const on = lineDiagramMirror.setSyncClock(!lineDiagramMirror.syncClock);
        syncChip.setAttribute('aria-pressed', String(on));
      }, 'diagram-chip diagram-mirror-sync');
      syncChip.id = 'diagram-mirror-sync';
      syncChip.setAttribute('aria-pressed', 'true');
      syncChip.hidden = true;
      syncChip.title = '半屏镜像下悬停运行图实时联动地图时间轴与轨道位置';

      const searchInput = document.createElement('input');
      searchInput.type = 'search';
      searchInput.className = 'diagram-search';
      searchInput.placeholder = '筛车次，如 G1';
      searchInput.autocomplete = 'off';
      searchInput.spellcheck = false;
      searchInput.setAttribute('aria-label', '筛选车次号');
      searchInput.oninput = () => {
        searchTerm = searchInput.value;
        syncControls();
        renderFooter();
        draw();
      };
      toolbar.append(searchInput);

      const stage = el('div', null, frame, 'diagram-stage');
      const statusBox = el('div', null, stage, 'diagram-loading');
      statusBox.hidden = true;
      canvas = document.createElement('canvas');
      canvas.className = 'diagram-canvas';
      canvas.setAttribute('role', 'img');
      canvas.setAttribute('aria-label', '线路列车时间里程运行图');
      stage.append(canvas);
      ctx = canvas.getContext('2d');

      el('div', null, frame, 'diagram-inspector');

      // Pointer interactions: hover, click-pin, drag-pan, wheel-zoom, header time-jump
      canvas.addEventListener('wheel', event => {
        event.preventDefault();
        const rect = canvas.getBoundingClientRect();
        const px = event.clientX - rect.left;
        const focusTime = px >= layout.left ? timeOfX(px) : (viewStart + viewEnd) / 2;
        zoomAround(event.deltaY > 0 ? 1.25 : 0.8, focusTime);
      }, {passive: false});

      canvas.addEventListener('pointerdown', event => {
        if (event.button !== 0) return;
        const rect = canvas.getBoundingClientRect();
        const px = event.clientX - rect.left;
        const py = event.clientY - rect.top;
        if (py < layout.top && px >= layout.left && dateStr) {
          // Clicking top time ruler jumps the live map clock to that exact time!
          const sec = Math.max(0, Math.min(86399, Math.round(timeOfX(px))));
          liveTimeline.jump(liveTimeline.midnight(dateStr) + sec * 1000);
          draw();
          return;
        }
        dragging = true;
        dragMoved = false;
        dragStartX = event.clientX;
        dragStartView = viewStart;
        try {
          canvas.setPointerCapture(event.pointerId);
        } catch {}
      });

      canvas.addEventListener('pointermove', event => {
        const rect = canvas.getBoundingClientRect();
        const px = event.clientX - rect.left;
        const py = event.clientY - rect.top;
        if (dragging) {
          const dx = event.clientX - dragStartX;
          if (Math.abs(dx) > 4) dragMoved = true;
          if (dragMoved) {
            const plotW = Math.max(1, layout.width - layout.left - layout.right);
            const span = viewEnd - viewStart;
            const dt = -(dx / plotW) * span;
            setZoomWindow(dragStartView + dt, dragStartView + dt + span);
          }
          return;
        }
        if (!currentData || px < layout.left || py < layout.top) {
          if (typeof lineDiagramMirror !== 'undefined' && lineDiagramMirror.isSplit) {
            lineDiagramMirror.clearMarker();
          }
          if (hoveredKey) {
            hoveredKey = null;
            canvas.style.cursor = py < layout.top && px >= layout.left ? 'pointer' : '';
            renderFooter();
            draw();
          }
          return;
        }
        const vis = filteredTrains();
        const hit = hitTestDiagram(vis, px, py, xOfTime, yOfKm, 8);
        const nextKey = hit ? hit.key : null;
        canvas.style.cursor = hit ? 'pointer' : 'grab';
        let mirrorChanged = false;
        if (typeof lineDiagramMirror !== 'undefined' && lineDiagramMirror.isSplit) {
          const hoverTime = timeOfX(px);
          const hoverKm = kmFromDiagramY(py, layout, currentData.totalKm);
          lineDiagramMirror.updateHover({
            px, py, timeSec: hoverTime, km: hoverKm, dateStr,
            stations: currentData.stations,
            tracks: activeLine?.tracks || null,
            trains: vis,
            xOfTime, yOfKm
          });
          mirrorChanged = true;
        }
        if (nextKey !== hoveredKey) {
          hoveredKey = nextKey;
          if (!pinnedKey) renderFooter();
          draw();
        } else if (mirrorChanged) {
          draw();
        }
      });

      canvas.addEventListener('pointerup', event => {
        if (!dragging) return;
        const wasMoved = dragMoved;
        dragging = false;
        dragMoved = false;
        try {
          if (canvas.hasPointerCapture?.(event.pointerId)) canvas.releasePointerCapture(event.pointerId);
        } catch {}
        if (wasMoved || !currentData) return;
        const rect = canvas.getBoundingClientRect();
        const px = event.clientX - rect.left;
        const py = event.clientY - rect.top;
        if (px < layout.left && py >= layout.top) {
          // Clicking a station on the left Y-axis opens that station on the map!
          const clicked = currentData.stations.reduce((best, st) => {
            const d = Math.abs(yOfKm(st.km) - py);
            return d < best.d ? {st, d} : best;
          }, {st: null, d: 18}).st;
          if (clicked) {
            dialog.close();
            void showStation(clicked.id);
          }
          return;
        }
        if (px >= layout.left && py >= layout.top) {
          const vis = filteredTrains();
          if (typeof lineDiagramMirror !== 'undefined' && lineDiagramMirror.isSplit) {
            const hoverTime = timeOfX(px);
            const hoverKm = kmFromDiagramY(py, layout, currentData.totalKm);
            const st = lineDiagramMirror.updateHover({
              px, py, timeSec: hoverTime, km: hoverKm, dateStr,
              stations: currentData.stations,
              tracks: activeLine?.tracks || null,
              trains: vis,
              xOfTime, yOfKm
            });
            if (st) {
              const sec = Math.max(0, Math.min(86399, Math.round(st.timeSec)));
              liveTimeline.jump(liveTimeline.midnight(dateStr) + sec * 1000);
              lineDiagramMirror.focusHoverOnMap(st);
            }
          }
          const hit = hitTestDiagram(vis, px, py, xOfTime, yOfKm, 12);
          pinnedKey = hit ? (pinnedKey === hit.key ? null : hit.key) : null;
          renderFooter();
          draw();
        }
      });

      canvas.addEventListener('pointerleave', () => {
        const hadMirror = typeof lineDiagramMirror !== 'undefined' && lineDiagramMirror.isSplit && Boolean(lineDiagramMirror.hoverState);
        if (hadMirror) lineDiagramMirror.clearMarker();
        if (!dragging && (hoveredKey || hadMirror)) {
          hoveredKey = null;
          if (!pinnedKey) renderFooter();
          draw();
        }
      });

      function cleanupUrlParam() {
        try {
          const url = new URL(location.href);
          if (url.searchParams.has('diagram')) {
            url.searchParams.delete('diagram');
            history.replaceState(null, '', url);
          }
        } catch {}
      }

      dialog.addEventListener('click', event => {
        if (event.target === dialog) {
          cleanupUrlParam();
          dialog.close();
        }
      });
      dialog.addEventListener('close', () => {
        if (dialog.open || switchingSplit) return;
        loadAbort = true;
        clearInterval(liveTickTimer);
        liveTickTimer = null;
        if (typeof lineDiagramMirror !== 'undefined') lineDiagramMirror.teardown(dialog);
        const sb = dialog.querySelector('#diagram-split-btn');
        if (sb) sb.setAttribute('aria-pressed', 'false');
        const sc = dialog.querySelector('#diagram-mirror-sync');
        if (sc) sc.hidden = true;
        cleanupUrlParam();
      });

      new ResizeObserver(() => draw()).observe(stage);
      new MutationObserver(() => draw()).observe(document.documentElement, {
        attributes: true,
        attributeFilter: ['data-theme']
      });
      return dialog;
    }

    async function open(line, points, initialDate = null, opts = null) {
      const stations = extractLineStations(points);
      if (stations.length < 2) return;
      const dlg = ensureDialog();
      const seq = ++loadSeq;
      loadAbort = false;
      activeLine = line;
      activeStations = stations;
      dirFilter = 'down';
      searchTerm = '';
      viewStart = 0;
      viewEnd = 86400;
      pendingFocusTrip = opts?.focusTrip || null;
      missingFocusNotice = '';
      const searchBox = dlg.querySelector('.diagram-search');
      if (searchBox) searchBox.value = '';
      dateStr = /^\d{4}-\d{2}-\d{2}$/.test(initialDate || '')
        ? initialDate : liveTimeline.iso(liveTimeline.time()).slice(0, 10);
      currentData = null;

      const titleEl = dlg.querySelector('#line-diagram-title');
      if (titleEl) titleEl.textContent = `${line.name} · 运行图`;
      const loadingEl = dlg.querySelector('.diagram-loading');
      if (loadingEl) {
        loadingEl.textContent = `正在加载 ${stations.length} 座沿线车站时刻表…`;
        loadingEl.hidden = false;
      }
      if (!dlg.open) {
        dlg.showModal();
        if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
      }
      renderFooter();

      await fetchLineData(stations, (done, total, msg) => {
        if (seq !== loadSeq || !loadingEl) return;
        loadingEl.textContent = `${msg} (${done}/${total})`;
      });
      if (seq !== loadSeq || loadAbort || !dlg.open) return;
      if (loadingEl) loadingEl.hidden = true;
      rebuildForCurrentDate(true);

      clearInterval(liveTickTimer);
      liveTickTimer = setInterval(() => {
        if (dlg.open && liveTimeline.playing) draw();
      }, 1000);
    }

    function pickBestDateForTrip(trip, preferredDate) {
      const timelineDate = liveTimeline.iso(liveTimeline.time()).slice(0, 10);
      const dates = Array.isArray(trip?.dates) ? trip.dates : [];
      if (!dates.length) return preferredDate || timelineDate;
      const isoDates = dates.map(d => d.length === 8 ? `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6)}` : d);
      const candidate = /^\d{4}-\d{2}-\d{2}$/.test(preferredDate || '') ? preferredDate : timelineDate;
      if (isoDates.includes(candidate)) return candidate;
      const projected = projectServiceDay(candidate);
      if (isoDates.includes(projected)) return candidate;
      return isoDates.find(d => d >= candidate) || isoDates[isoDates.length - 1] || candidate;
    }

    async function openForTripLine(lineName, trip, preferredDate = null) {
      if (!lineName || !trip) return;
      const dlg = ensureDialog();
      const seq = ++loadSeq;
      loadAbort = false;
      currentData = null;
      pinnedKey = null;
      hoveredKey = null;
      missingFocusNotice = '';
      const titleEl = dlg.querySelector('#line-diagram-title');
      if (titleEl) titleEl.textContent = `${lineName} · 运行图`;
      const metaEl = dlg.querySelector('.diagram-stats');
      if (metaEl) metaEl.textContent = '';
      const loadingEl = dlg.querySelector('.diagram-loading');
      if (loadingEl) {
        loadingEl.textContent = `正在加载 ${lineName} 线路资料…`;
        loadingEl.hidden = false;
      }
      if (!dlg.open) {
        dlg.showModal();
        if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
      }
      renderFooter();

      try {
        let line = await get('/api/line/' + encodeURIComponent(lineName));
        if (line?.mapUnresolved && line.candidates?.length === 1) {
          line = await get('/api/line/' + encodeURIComponent(line.candidates[0].id));
        }
        if (seq !== loadSeq || loadAbort || !dlg.open) return;
        const points = line?.points?.length ? line.points : line?.gtfsPoints || [];
        const stations = extractLineStations(points);
        if (stations.length < 2) {
          if (loadingEl) loadingEl.textContent = `${lineName} 暂无可用运行图站序`;
          return;
        }
        const chosenDate = pickBestDateForTrip(trip, preferredDate);
        const trainNumber = typeof formatTrainNumbers === 'function' ? formatTrainNumbers(trip) : (trip.number || '');
        await open(line, points, chosenDate, {
          focusTrip: {tripId: trip.id, trainNumber, serviceDate: chosenDate}
        });
      } catch (err) {
        if (seq === loadSeq && loadingEl) {
          loadingEl.textContent = `加载 ${lineName} 失败（${err.message}）`;
        }
      }
    }

    function attachToLinePanel(line, points, hostPanel) {
      if (!hostPanel) return;
      const stations = extractLineStations(points);
      let bar = hostPanel.querySelector('.line-diagram-entry');
      if (stations.length < 2) {
        bar?.remove();
        return;
      }
      if (!bar) {
        bar = el('div', null, null, 'line-diagram-entry');
        const heading = hostPanel.querySelector('.panel-heading') || hostPanel.firstElementChild;
        if (heading?.nextSibling) hostPanel.insertBefore(bar, heading.nextSibling);
        else hostPanel.prepend(bar);
      }
      bar.replaceChildren();
      const btn = action(bar, `查看运行图（时间–里程 · ${stations.length} 站）`, () => void open(line, points), 'line-diagram-open-btn');
      btn.id = 'open-line-diagram';
      btn.title = '纯前端按沿线车站实时绘制单日上下行斜线运行图';
      const urlParams = new URLSearchParams(location.search);
      if (urlParams.get('diagram') === '1') {
        void open(line, points, urlParams.get('date'));
      }
    }

    return {
      open,
      openForTripLine,
      attachToLinePanel,
      get data() { return currentData; },
      get isOpen() { return Boolean(dialog?.open); },
      get pinnedKey() { return pinnedKey; },
      get view() { return {viewStart, viewEnd, dateStr, dirFilter, classFilter}; },
      setZoomWindow
    };
  })();
}

