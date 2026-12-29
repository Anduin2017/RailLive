'use strict';

function stationOverview(station, body, onSelectCall = null) {
  const overviewCard = el('div', null, body, 'station-overview-card');
  if (station.hasTimetable && station.trains?.length && onSelectCall) {
    const summary = el('div', null, overviewCard, 'station-call-summary');
    for (const [call, label] of Object.entries(stationCallLabels)) {
      const count = station.trains.filter(train => train.kind === call).length;
      const btn = action(summary, null, () => onSelectCall(call), 'station-call-stat');
      if (!count) btn.classList.add('is-zero');
      el('span', label, btn);
      el('strong', String(count), btn);
    }
  }
  const facts = el('dl', null, overviewCard, 'station-facts');
  const bureaus = [...new Set(station.lines.map(line => line.bureau).filter(Boolean))];
  const regions = [...new Set(station.lines.map(line => line.region).filter(Boolean))];
  for (const [label, value] of [
    ['电报码', station.teleCode],
    ['时刻表站点代码', station.hasTimetable && station.id !== station.teleCode ? station.id : null],
    ['同站时刻表编号', station.alternateCodes?.join('、')],
    ['运营', station.operators?.join('、') || bureaus.map(bureau => bureau === '香港' ? bureau : bureau + '局').join('、')],
    ['所在地区', station.location || regions.join('、')]
  ]) {
    if (!value) continue;
    const item = el('div', null, facts);
    el('dt', label, item);
    el('dd', value, item);
  }
  if (station.coordinateQuality === 'interpolated') {
    el('p', station.mapPosition ? '时刻表坐标由邻站估算，地图已使用原站点位。' : '时刻表坐标由邻站估算，本站的准确点位待核实。', body, 'meta');
  }
  if (station.positionDifferenceKm) {
    el('p', `原站与时刻表的点位相距约 ${station.positionDifferenceKm} 公里，地图使用原站位置。`, body, 'meta');
  }
  el('h3', '接入线路', body);
  if (station.otherSourceLines?.length) {
    const extra = el('details', null, body);
    el('summary', '原站线路站序另有收录', extra);
    for (const edge of station.otherSourceLines) action(extra, edge.line, () => showLine(edge.eid));
  }
  if (station.gtfsDifferences?.length) {
    const extra = el('details', null, body, 'gtfs-connections');
    el('summary', '对照 GTFS 配套线路表（' + station.gtfsDifferences.length + ' 条差异）', extra);
    el('p', '以下记录使用 GTFS 配套站序；点击可查看该表的完整范围。', extra, 'meta');
    for (const row of station.gtfsDifferences) {
      const item = el('p', null, extra);
      action(item, row.line, () => showLine(row.line, 'gtfs'));
      el('small', ' ' + [row.previous,station.name,row.next].filter(Boolean).join(' → '), item);
    }
  }
  if (!station.lines.length) {
    el('p', station.sourceCard ? '原站站卡未列出接入线路。' : '未取得本站的接入线路资料。', body, 'meta');
    return;
  }
  if (!station.sourceCard) el('p', station.relationSource === 'line-sequence' ? '原站站卡未提供线路关系。以下线路的原站站序收录了本站，邻站按表中顺序显示。' : '原站站卡关系未收录，以下按 GTFS 配套线路表站序显示。', body, 'meta');
  for (const line of station.lines) {
    const card = el('article', null, body, 'station-line');
    const lineType = line.railType === 'LINK' ? '联络线' : line.railType || '类型未知';
    if (lineType === '高速铁路') card.classList.add('station-line-high-speed');
    if (lineType === '快速铁路') card.classList.add('station-line-fast');
    if (lineType === '普速铁路') card.classList.add('station-line-conventional');
    const heading = el('h4', null, card);
    const lineButton = action(heading, null, () => showLine(line.eid || line.line, line.source === 'gtfs' ? 'gtfs' : '', station), 'station-line-link');
    lineButton.setAttribute('aria-label', `查看${line.line}详情（${lineType}）`);
    if (/^#[0-9a-f]{6}$/i.test(line.color || '')) {
      const swatch = el('span', null, lineButton, 'source-line-swatch');
      swatch.style.backgroundColor = line.color;
      swatch.title = '中国铁路地图站卡配色';
    }
    el('span', line.line, lineButton, 'station-line-name');
    el('span', lineType, lineButton, 'station-line-type');
    el('span', '›', lineButton, 'station-line-arrow').setAttribute('aria-hidden', 'true');
    if (line.directions) {
      const neighbors = el('div', null, card, 'line-neighbors');
      for (const [side,label] of [['previous','前一站'], ['next','后一站']]) {
        for (const direction of line.directions[side]) {
          if (!direction.name && !direction.destination) continue;
          const item = el('div', null, neighbors);
          el('small', label, item);
          if (direction.id) action(item, direction.name, () => showStation(direction.id));
          else if (direction.name) el('span', direction.name, item);
          if (direction.destination) el('small', direction.destination + '方向', item);
        }
      }
      for (const [side,label] of [['previous','线路起点'], ['next','线路终点']]) {
        const entries = line.directions[side];
        if (entries.length && entries.every(entry => entry.status === 'END' && !entry.name)) {
          el('small', line.source === 'line-sequence' ? label.replace('线路', '站序') : label, card, 'line-endpoint');
        }
      }
      continue;
    }
    if (!line.previous && !line.next) {
      el('small', '线路表未列出相邻站', card, 'station-line-source');
      continue;
    }
    const neighbors = el('div', null, card, 'line-neighbors');
    for (const [label, name, id] of [
      ['前一站', line.previous, line.previousId],
      ['后一站', line.next, line.nextId]
    ]) {
      if (!name) continue;
      const item = el('div', null, neighbors);
      const caption = el('div', null, item, 'line-neighbor-caption');
      el('span', label, caption);
      if (!line.previous) el('span', '线路起点', caption, 'line-endpoint');
      if (!line.next) el('span', '线路终点', caption, 'line-endpoint');
      if (id) action(item, name, () => showStation(id));
      else el('div', name, item);
    }
  }
}

const stationCallLabels = {origin: '始发', through: '经停', terminal: '终到'};

function stationTimetableTab(station, body, initialMode = 'live', drill = null, statsState = null, onBackToStats = null, onResetAll = null) {
  function orderTime(train) {
    const time = train.arrival || train.departure;
    return time ? showTime(time).slice(0, 5) : '99:99';
  }
  const sourceTrains = drill?.rows ?? station.trains;
  const rows = [...sourceTrains].sort((a, b) => orderTime(a).localeCompare(orderTime(b)));

  if (drill) {
    const context = el('div', null, body, 'stats-drilldown');
    el('strong', drill.label, context);
    if (statsState?.line) {
      el('span', `${statsState.lineName} · ${stationLineSides[statsState.side]}`, context);
    }
    if (onBackToStats) action(context, '返回统计', onBackToStats);
    if (onResetAll) action(context, '查看本站全部时刻', onResetAll);
  }

  const filters = el('div', null, body, 'station-filters');
  filters.setAttribute('role', 'group');
  filters.setAttribute('aria-label', '时刻表视图与筛选');

  const choices = [];
  if (!drill) choices.push(['live', '即将到发', null]);
  choices.push(['all', '全部', rows.length]);
  for (const [kind, label] of Object.entries(stationCallLabels)) {
    const count = rows.filter(train => train.kind === kind).length;
    if (count > 0 || kind === initialMode) choices.push([kind, label, count]);
  }

  const filterButtons = choices.map(([mode, label, count]) => {
    const text = count === null ? label : `${label} ${count}`;
    const button = action(filters, text, () => render(mode));
    button.dataset.timetableMode = mode;
    return {mode, button};
  });
  const content = el('div', null, body, 'station-timetable-content');

  function render(mode) {
    for (const filter of filterButtons) filter.button.setAttribute('aria-pressed', String(filter.mode === mode));
    content.replaceChildren();
    if (mode === 'live' && !drill) {
      openStationBoard(station, content);
      return;
    }
    const filtered = mode === 'all' ? rows : rows.filter(train => train.kind === mode);
    el('p', '按到站时间排列，始发车按离站时间。次日以列车始发日为准。', content, 'meta');
    if (!filtered.length) {
      el('p', '快照中没有符合条件的列车。', content, 'meta');
      return;
    }
    const table = el('table', null, content, 'station-trains');
    const header = el('tr', null, table.createTHead());
    for (const title of ['车次', '始发 → 终到', '到站', '离站']) el('th', title, header);
    const tbody = table.createTBody();
    for (const train of filtered) {
      const row = el('tr', null, tbody);
      const number = el('td', null, row);
      action(number, train.number, () => showTrip(train.id));
      el('span', stationCallLabels[train.kind], number, `station-call station-call-${train.kind}`);
      const endpoints = el('td', null, row, 'station-endpoints');
      el('span', train.origin, endpoints);
      el('strong', `→ ${train.destination}`, endpoints);
      el('td', showTime(train.arrival), row, 'station-time');
      el('td', showTime(train.departure), row, 'station-time');
    }
  }
  const startMode = drill ? 'all' : initialMode;
  render(filterButtons.some(f => f.mode === startMode) ? startMode : filterButtons[0].mode);
}

function renderStation(station, initialTab = 'info') {
  const stationTitle = station.name.endsWith('站') ? station.name : `${station.name}站`;
  const shareKey = station.hasTimetable ? station.name : (station.kid || station.id);
  syncShareState({station: shareKey}, `${stationTitle}${pageBrandSuffix}`);
  section(station.name, true, {
    kind: 'station',
    id: station.id || station.kid,
    label: station.name,
    sub: station.location || station.teleCode || ''
  });
  if (station.sourceStale) el('p', '原站刷新失败，当前展示上一次成功取得的站卡。', panel, 'meta');
  if (station.pinyin) el('p', station.pinyin, panel, 'station-pinyin');
  if (!station.hasTimetable) {
    el('p', '本站尚未关联本地时刻表。', panel, 'meta');
    if (station.boardCandidate) {
      action(panel, '查看同名同电报码车站的时刻表', () => {
        showStation(station.boardCandidate);
      });
    }
    stationOverview(station, panel);
    return;
  }

  const tabs = el('div', null, panel, 'station-tabs');
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', '车站信息');
  const body = el('div', null, panel, 'station-tab-content');
  const statsState = {line: '', side: 'either'};
  const tabDefs = [
    ['info', '车站信息'],
    ['reach', '通达范围'],
    ['timetable', '时刻表'],
    ['stats', '统计']
  ];

  function selectTab(tabId, mode = 'live', drill = null) {
    if (tabId !== 'reach' && typeof stationIsochrone !== 'undefined' && stationIsochrone.active) {
      stationIsochrone.close();
    }
    for (const btn of tabs.children) {
      btn.setAttribute('aria-pressed', String(btn.dataset.stationTab === tabId));
    }
    body.replaceChildren();
    if (tabId === 'reach') {
      if (typeof stationIsochrone !== 'undefined' && station.trains?.length) {
        void stationIsochrone.open(station, body);
      } else {
        el('p', '本站暂无可用的直达通达数据。', body, 'meta');
      }
      return;
    }
    if (tabId === 'timetable') {
      stationTimetableTab(
        station,
        body,
        mode,
        drill,
        statsState,
        () => {
          selectTab('stats');
          statsState.request?.then(() => {
            if (body.querySelector('.stats-charts')) panel.scrollTop = drill.position;
          }).catch(() => {});
        },
        () => selectTab('timetable', 'all')
      );
      return;
    }
    if (tabId === 'stats') {
      renderStationStats(station, body, statsState, (label, rows) => {
        const position = panel.scrollTop;
        selectTab('timetable', 'all', {label, rows, position});
        panel.scrollTop = 0;
      });
      return;
    }
    stationOverview(station, body, call => selectTab('timetable', call));
  }

  for (const [id, label] of tabDefs) {
    const btn = action(tabs, label, () => selectTab(id));
    btn.dataset.stationTab = id;
  }
  selectTab(tabDefs.some(([id]) => id === initialTab) ? initialTab : 'info');
}

function showStation(id, focusView = followView.station, initialTab = 'info') {
  if (typeof theaterMode !== 'undefined' && theaterMode.active) theaterMode.setActive(false);
  clearMapSelection(false);
  return updatePanel(() => get('/api/station/' + encodeURIComponent(id)), station => {
    renderStation(station, initialTab);
    const center=station.mapPosition || (hasPosition(station) && toMapCoordinates([station.lon, station.lat]));
    if (!center) return;
    selectedStation={type:'Feature',properties:{name:station.name,kid:station.kid || station.id},geometry:{type:'Point',coordinates:center}};
    stationSymbols.select();
    if (map && focusView && initialTab !== 'reach') {
      map.easeTo({center, zoom: Math.max(map.getZoom(), 11.5),
        offset:[0,-mobileFocusShift()]});
    }
  });
}

function stationDistance(station, [lon, lat]) {
  if (!station.mapPosition && !hasPosition(station)) return Infinity;
  const [stationLon, stationLat] = station.mapPosition || toMapCoordinates([station.lon, station.lat]);
  return Math.hypot((stationLon - lon) * Math.cos(lat * Math.PI / 180), stationLat - lat);
}
