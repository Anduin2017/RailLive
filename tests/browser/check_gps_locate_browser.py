"""Verify pure-local browser GPS locate, GCJ-02 alignment, 3-state control, riding-train match, and mobile layout."""
import asyncio
import sys

from browser_driver import drive

INIT_SCRIPT = """
(() => {
  // Deterministic daytime Beijing timestamp (2026-12-28 14:30:00+08:00) so LIVE mode has dense trains at any test hour.
  const FIXED_EPOCH = Date.parse('2026-12-28T14:30:00+08:00');
  const startReal = Date.now();
  Date.now = () => FIXED_EPOCH + (Date.now._real() - startReal);
  Date.now._real = (() => { const orig = Date.now; return () => orig.call(Date); })();
  // Fix circularity: bind orig before overwrite.
})();
"""

# Clean, non-circular init script with geolocation & network spy.
INIT_SCRIPT = """
(() => {
  const realNow = Date.now.bind(Date);
  const startReal = realNow();
  const FIXED_EPOCH = Date.parse('2026-12-28T14:30:00+08:00');
  Date.now = () => FIXED_EPOCH + (realNow() - startReal);

  const spy = {
    watchCalls: 0,
    clearCalls: 0,
    getCalls: 0,
    nextId: 1,
    watchers: new Map(),
    requests: [],
    emit(coords, timestamp = Date.now()) {
      const pos = {
        coords: {
          latitude: coords.latitude,
          longitude: coords.longitude,
          accuracy: coords.accuracy ?? 25,
          altitude: null,
          altitudeAccuracy: null,
          heading: coords.heading ?? null,
          speed: coords.speed ?? null
        },
        timestamp
      };
      for (const {ok} of spy.watchers.values()) ok(pos);
    },
    fail(code) {
      const err = {code, message: 'mock error ' + code};
      for (const {fail} of [...spy.watchers.values()]) fail && fail(err);
    }
  };
  window.__gpsSpy = spy;

  const mockGeo = {
    getCurrentPosition() { spy.getCalls++; },
    watchPosition(ok, fail) {
      spy.watchCalls++;
      const id = spy.nextId++;
      spy.watchers.set(id, {ok, fail});
      return id;
    },
    clearWatch(id) {
      spy.clearCalls++;
      spy.watchers.delete(id);
    }
  };
  Object.defineProperty(navigator, 'geolocation', {
    configurable: true,
    get: () => mockGeo
  });

  const origFetch = window.fetch.bind(window);
  window.fetch = (...args) => {
    const url = typeof args[0] === 'string' ? args[0] : (args[0]?.url || '');
    spy.requests.push(url);
    return origFetch(...args);
  };
})();
"""


async def check_desktop(ev, wait):
    # 1. Strict privacy: zero geolocation calls before user clicks #gps-locate.
    before = await ev("""(() => ({
        watchCalls: window.__gpsSpy.watchCalls,
        getCalls: window.__gpsSpy.getCalls,
        state: gpsLocate.state,
        btnState: document.querySelector('#gps-locate')?.dataset.state,
        hasMarker: Boolean(document.querySelector('.gps-user-marker')),
        pillHidden: document.querySelector('#gps-train-pill')?.hidden,
        statusHidden: document.querySelector('#gps-status')?.hidden
    }))()""")
    assert before == {
        'watchCalls': 0, 'getCalls': 0, 'state': 'off', 'btnState': 'off',
        'hasMarker': False, 'pillHidden': True, 'statusHidden': True
    }, before

    # 2. Click locate -> locating -> emit stationary Suzhou SIP WGS-84 fix -> verify GCJ-02 alignment & zero pill.
    await ev("document.querySelector('#gps-locate').click()")
    await wait("gpsLocate.state === 'locating' && window.__gpsSpy.watchCalls === 1")
    await ev("window.__gpsSpy.emit({longitude: 120.6622, latitude: 31.3384, accuracy: 35, speed: 0, heading: null})")
    await wait("gpsLocate.state === 'follow' && document.querySelector('.gps-user-marker')")

    fix_check = await ev("""(() => {
        const expected = toMapCoordinates([120.6622, 31.3384]);
        const pos = gpsLocate.position;
        const dx = Math.abs(pos.mapCoord[0] - expected[0]);
        const dy = Math.abs(pos.mapCoord[1] - expected[1]);
        const shiftFromRaw = Math.hypot(pos.mapCoord[0] - 120.6622, pos.mapCoord[1] - 31.3384);
        const coneHidden = document.querySelector('.gps-heading-cone')?.hidden;
        const pillHidden = document.querySelector('#gps-train-pill')?.hidden;
        const acc = map.getSource('gps-accuracy')?._data;
        const ringLen = acc?.features?.[0]?.geometry?.coordinates?.[0]?.length || 0;
        const leakedUrl = location.search.includes('120.66') || location.search.includes('31.33');
        const leakedStore = Object.values(localStorage).some(v => v.includes('120.66') || v.includes('31.33'));
        const leakedReq = window.__gpsSpy.requests.some(u => u.includes('120.6622') || u.includes('31.3384'));
        return {dx, dy, shiftFromRaw, coneHidden, pillHidden, ringLen, leakedUrl, leakedStore, leakedReq};
    })()""")
    assert fix_check['dx'] < 1e-6 and fix_check['dy'] < 1e-6, fix_check
    assert fix_check['shiftFromRaw'] > 0.002, fix_check  # GCJ-02 correction applied in Mainland China
    assert fix_check['coneHidden'] is True and fix_check['pillHidden'] is True, fix_check
    assert fix_check['ringLen'] == 49, fix_check
    assert not fix_check['leakedUrl'] and not fix_check['leakedStore'] and not fix_check['leakedReq'], fix_check

    # 3. Drag unlocks follow -> located; click re-centers -> follow; click again -> off & clearWatch.
    await ev("void map.fire('dragstart')")
    await wait("gpsLocate.state === 'located' && document.querySelector('#gps-locate').dataset.state === 'located'")
    assert await ev("Boolean(document.querySelector('.gps-user-marker'))")
    await ev("document.querySelector('#gps-locate').click()")
    await wait("gpsLocate.state === 'follow'")
    await ev("document.querySelector('#gps-locate').click()")
    await wait("gpsLocate.state === 'off' && !document.querySelector('.gps-user-marker') && window.__gpsSpy.clearCalls === 1")

    # 4. Permission denied error shows privacy-clear toast and returns cleanly to off.
    await ev("document.querySelector('#gps-locate').click()")
    await wait("gpsLocate.state === 'locating'")
    await ev("window.__gpsSpy.fail(1)")
    await wait("gpsLocate.state === 'off' && !document.querySelector('#gps-status').hidden")
    toast = await ev("document.querySelector('#gps-status').textContent")
    assert '未授予浏览器定位权限' in toast and '绝不上传' in toast, toast

    # 5. Riding-a-train scenario: wait for real live moving trains around Suzhou SIP, verify opposite-direction rejected,
    #    same-direction matched -> pill appears -> click opens train panel -> inline GPS speed badge renders -> pause hides badge.
    await ev("void map.jumpTo({center: toMapCoordinates([120.6622, 31.3384]), zoom: 9.5});")
    await wait("regionLive.activeTrains().some(t => !t.parked && Number.isFinite(t.bearing))")
    target = await ev("""(() => {
        const t = regionLive.activeTrains().find(x => !x.parked && Number.isFinite(x.bearing));
        const [lon, lat] = fromMapCoordinates(t.coord[0], t.coord[1]);
        return {id: t.id, day: t.day, number: t.number, bearing: t.bearing, lon, lat};
    })()""")
    assert target and target['number'], target

    await ev("document.querySelector('#gps-locate').click()")
    await wait("gpsLocate.state === 'locating'")
    # Emit opposite-direction fix at 306 km/h (85 m/s) -> must NOT match oncoming train.
    norm_bearing = (target['bearing'] % 360 + 360) % 360
    opp_bearing = (norm_bearing + 180) % 360
    await ev(f"window.__gpsSpy.emit({{longitude: {target['lon']}, latitude: {target['lat']}, accuracy: 20, speed: 85, heading: {opp_bearing}}})")
    await wait("gpsLocate.state === 'follow'")
    assert await ev("document.querySelector('#gps-train-pill').hidden === true"), "Oncoming train should not match!"

    # Emit same-direction fix at 306 km/h (85 m/s) -> pill must appear with train number & GPS speed.
    await ev(f"window.__gpsSpy.emit({{longitude: {target['lon']}, latitude: {target['lat']}, accuracy: 20, speed: 85, heading: {norm_bearing}}})")
    await wait("!document.querySelector('#gps-train-pill').hidden")
    pill_info = await ev("""(() => ({
        text: document.querySelector('#gps-train-pill').innerText,
        coneHidden: document.querySelector('.gps-heading-cone')?.hidden,
        matchNum: gpsLocate.match?.number
    }))()""")
    assert target['number'] in pill_info['text'] and 'GPS 306 km/h' in pill_info['text'], pill_info
    assert pill_info['coneHidden'] is False and pill_info['matchNum'] == target['number'], pill_info

    # Click '查看车次' -> opens train panel, hides redundant pill, shows inline GPS speed badge.
    await ev("document.querySelector('.gps-train-open').click()")
    await wait(f"document.querySelector('#panel').innerText.includes({target['number']!r}) && document.querySelector('#gps-train-pill').hidden")
    await wait("document.querySelector('.journey-gps') && !document.querySelector('.journey-gps').hidden")
    hero_gps = await ev("document.querySelector('.journey-gps').textContent")
    assert 'GPS 实测 306 km/h' in hero_gps and '仅本地计算' in hero_gps, hero_gps

    # Leaving LIVE mode (pausing/jumping timeline) suppresses GPS train match & inline badge.
    await ev("liveTimeline.jump(liveTimeline.time() - 3600000)")
    await wait("gpsLocate.match === null && document.querySelector('.journey-gps').hidden")

    # Clean turn off.
    await ev("gpsLocate.stop()")
    assert await ev("gpsLocate.state === 'off'")
    print("Desktop GPS locate & riding-train match verified OK.")


async def check_mobile(ev, wait):
    # Verify mobile (390x844) button placement, auto-closing search sheet on locate, and zero UI overlap.
    await ev("document.querySelector('#gps-locate').click()")
    await wait("gpsLocate.state === 'locating' && document.querySelector('#sidebar').dataset.window === 'closed'")

    await ev("void map.jumpTo({center: toMapCoordinates([120.6622, 31.3384]), zoom: 9.5});")
    await wait("regionLive.activeTrains().some(t => !t.parked && Number.isFinite(t.bearing))")
    target = await ev("""(() => {
        const t = regionLive.activeTrains().find(x => !x.parked && Number.isFinite(x.bearing));
        const [lon, lat] = fromMapCoordinates(t.coord[0], t.coord[1]);
        return {bearing: t.bearing, lon, lat};
    })()""")
    norm_bearing = (target['bearing'] % 360 + 360) % 360
    await ev(f"window.__gpsSpy.emit({{longitude: {target['lon']}, latitude: {target['lat']}, accuracy: 20, speed: 80, heading: {norm_bearing}}})")
    await wait("!document.querySelector('#gps-train-pill').hidden")

    rects = await ev("""(() => {
        const r = sel => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const b = el.getBoundingClientRect();
            return {left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width, height: b.height};
        };
        return {
            gpsBtn: r('#gps-locate'),
            basemap: r('.basemap-control'),
            tools: r('.map-panel-tools'),
            pill: r('#gps-train-pill'),
            rightCtrl: r('.mapboxgl-ctrl-top-right')
        };
    })()""")

    def overlaps(a, b):
        return a['left'] < b['right'] and a['right'] > b['left'] and a['top'] < b['bottom'] and a['bottom'] > b['top']

    assert not overlaps(rects['gpsBtn'], rects['basemap']), rects
    assert not overlaps(rects['pill'], rects['tools']), rects
    assert not overlaps(rects['pill'], rects['basemap']), rects
    assert not overlaps(rects['pill'], rects['gpsBtn']), rects
    assert rects['pill']['right'] <= 390 and rects['pill']['left'] >= 0, rects
    print("Mobile (390x844) GPS layout & non-overlap verified OK.")


async def main():
    port = sys.argv[1]
    await drive(port, check_desktop, init_script=INIT_SCRIPT)
    await drive(port, check_mobile, viewport=(390, 844), init_script=INIT_SCRIPT)


if __name__ == '__main__':
    asyncio.run(main())
