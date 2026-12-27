"""Verify Railfan Spotter mode, 2 m showcase landmarks, deep links, dark theme, and mobile layout."""
import asyncio
import sys
import urllib.request

from browser_driver import drive


async def check_desktop(ev, wait):
    # 1. Showcase strip visible in initial search panel (6 landmarks + quick spotter button).
    init_info = await ev("""(() => {
      const strip = document.querySelector('#showcase-strip');
      const chips = [...document.querySelectorAll('.showcase-chip')].map(b => b.dataset.landmark);
      const btn = document.querySelector('#spotter-toggle');
      const rect = btn.getBoundingClientRect();
      const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      return {
        visible: !!strip && strip.getClientRects().length > 0,
        chips,
        spotterHittable: btn.contains(hit),
        state: btn.dataset.state,
      };
    })()""")
    assert init_info['visible'], init_info
    assert len(init_info['chips']) == 6 and 'chunshen' in init_info['chips'], init_info
    assert init_info['spotterHittable'] and init_info['state'] == 'off', init_info

    # 2. Clicking a 2 m showcase landmark flies to z>=15, closes sidebar, and updates ?view=.
    await ev("document.querySelector('.showcase-chip[data-landmark=chunshen]').click()")
    await wait("!map.isMoving() && map.getZoom() >= 15.2")
    lm_state = await ev("""({
      zoom: map.getZoom(),
      hidden: sidebar.hidden,
      view: new URLSearchParams(location.search).get('view'),
    })""")
    assert lm_state['hidden'] and lm_state['view'] == '121.35877,31.08824,15.6', lm_state

    # 3. Jump to busy daytime schedule (2026-12-28 14:25) and pick Chunshen Junction via map click.
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (14 * 3600 + 25 * 60) * 1000)")
    await ev("document.querySelector('#spotter-toggle').click()")
    await wait("railSpotter.picking === true && !document.querySelector('#spotter-pick-banner').hidden")
    banner_info = await ev("""(() => {
      const banner = document.querySelector('#spotter-pick-banner');
      const cancel = banner.querySelector('.spotter-banner-cancel');
      const r = cancel.getBoundingClientRect();
      return {
        state: document.querySelector('#spotter-toggle').dataset.state,
        cursor: map.getCanvas().style.cursor,
        cancelHittable: cancel.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)),
      };
    })()""")
    assert banner_info == {'state': 'picking', 'cursor': 'crosshair', 'cancelHittable': True}, banner_info

    # Click center of Chunshen Junction tracks on canvas.
    await ev("""(() => {
      const canvas = map.getCanvas();
      const rect = canvas.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      for (const type of ['mousedown', 'mouseup', 'click']) {
        canvas.dispatchEvent(new MouseEvent(type, {
          clientX: cx, clientY: cy, button: 0, buttons: type === 'mousedown' ? 1 : 0, bubbles: true, view: window
        }));
      }
    })()""")
    await wait("!!document.querySelector('#spotter-body .spotter-row') && !document.querySelector('.spotter-status')?.textContent.includes('正在扫描')")
    scan_350 = await ev("""({
      rows: document.querySelectorAll('#spotter-body .spotter-row').length,
      hits: railSpotter.hits.length,
      spotParam: new URLSearchParams(location.search).get('spot'),
      dateParam: new URLSearchParams(location.search).get('date'),
      bannerHidden: document.querySelector('#spotter-pick-banner').hidden,
      btnState: document.querySelector('#spotter-toggle').dataset.state,
      hasOverlay: !!map.getSource('spotter-overlay'),
      firstText: document.querySelector('#spotter-body .spotter-row')?.textContent || '',
    })""")
    assert scan_350['rows'] >= 40 and scan_350['rows'] == scan_350['hits'], scan_350
    assert scan_350['spotParam'] and scan_350['spotParam'].endswith(',350') and scan_350['dateParam'] == '2026-12-28', scan_350
    assert scan_350['bannerHidden'] and scan_350['btnState'] == 'active' and scan_350['hasOverlay'], scan_350

    # 4. Radius refinement (50m <= 150m <= 350m) & window + class filter chips.
    await ev("[...document.querySelectorAll('.spotter-chip')].find(b => b.textContent === '50m').click()")
    await wait("!document.querySelector('.spotter-status')?.textContent.includes('正在扫描')")
    hits_50 = await ev("railSpotter.hits.length")
    await ev("[...document.querySelectorAll('.spotter-chip')].find(b => b.textContent === '150m').click()")
    await wait("!document.querySelector('.spotter-status')?.textContent.includes('正在扫描')")
    hits_150 = await ev("railSpotter.hits.length")
    assert hits_50 <= hits_150 <= scan_350['hits'] and hits_150 >= 20, (hits_50, hits_150, scan_350['hits'])

    # Switching to '当前 ±1h' updates URL with ',around' and narrows the window cleanly.
    await ev("[...document.querySelectorAll('.spotter-chip')].find(b => b.textContent === '当前 ±1h').click()")
    await wait("!document.querySelector('.spotter-status')?.textContent.includes('正在扫描')")
    around_win = await ev("""({
      total: railSpotter.hits.length,
      spotParam: new URLSearchParams(location.search).get('spot'),
    })""")
    assert 5 <= around_win['total'] <= hits_150 and around_win['spotParam'].endswith(',150,around'), around_win

    # Class filter: 动车组 + 普速 must partition 全部.
    await ev("[...document.querySelectorAll('.spotter-chip')].find(b => b.textContent === '动车组').click()")
    fast_rows = await ev("document.querySelectorAll('#spotter-body .spotter-row').length")
    await ev("[...document.querySelectorAll('.spotter-chip')].find(b => b.textContent === '普速').click()")
    conv_rows = await ev("document.querySelectorAll('#spotter-body .spotter-row').length")
    await ev("[...document.querySelectorAll('.spotter-chip')].find(b => b.textContent === '全部').click()")
    assert fast_rows + conv_rows == around_win['total'] and fast_rows > 0, (fast_rows, conv_rows, around_win['total'])

    # 5. Click first passing row -> jumps to passTimeMs - 8s and plays at 1x.
    first_pass_ms = await ev("railSpotter.hits[0].passTimeMs")
    await ev("document.querySelector('#spotter-body .spotter-row-main').click()")
    play_state = await ev("({playing: liveTimeline.playing, rate: liveTimeline.playbackRate, time: liveTimeline.time()})")
    assert play_state['playing'] and play_state['rate'] == 1, play_state
    assert abs((play_state['time'] - (first_pass_ms - 8000))) < 3000, (play_state, first_pass_ms)
    await ev("liveTimeline.jump(liveTimeline.time())")  # pause playback cleanly

    # 6. Dark theme updates spotter map paint and panel styles cleanly.
    await ev("document.querySelector('#theme-toggle').click()")
    dark_spot = await ev("""({
      theme: document.documentElement.dataset.theme,
      ring: map.getPaintProperty('spotter-radius-ring', 'line-color'),
      pin: map.getPaintProperty('spotter-pin', 'circle-color'),
      rowBg: getComputedStyle(document.querySelector('#spotter-body .spotter-row')).backgroundColor,
    })""")
    assert dark_spot['theme'] == 'dark' and dark_spot['ring'] == '#38bdf8' and dark_spot['pin'] == '#fbbf24', dark_spot
    assert dark_spot['rowBg'] in ('rgb(23, 34, 45)', 'rgb(21, 45, 40)'), dark_spot
    assert await ev("!!document.querySelector('#spotter-body .spotter-row.is-next')")
    await ev("document.querySelector('#theme-toggle').click(); localStorage.removeItem('rails.theme')")

    # 7. Clicking '详情' opens trip details and clears spotter overlay.
    await ev("document.querySelector('#spotter-body .spotter-detail-btn').click()")
    await wait("!!document.querySelector('#panel h2') && !document.querySelector('#spotter-body')")
    assert await ev("railSpotter.active === null")

    # 8. Cold-start ?spot= deep link with windowId & date auto-opens and scans.
    await ev("location.assign('./?spot=118.79305,31.97080,150,morning&date=2026-12-28')")
    await wait("document.body?.dataset.mapReady === 'true'")
    await wait("!!document.querySelector('#spotter-body .spotter-row') && !document.querySelector('.spotter-status')?.textContent.includes('正在扫描')")
    deep_info = await ev("""({
      active: railSpotter.active,
      rows: document.querySelectorAll('#spotter-body .spotter-row').length,
      winPressed: document.querySelector('.spotter-chip[aria-pressed=true]:nth-of-type(2)')?.textContent || '',
    })""")
    assert deep_info['active']['windowId'] == 'morning' and deep_info['rows'] >= 10, deep_info
    print('Desktop Railfan Spotter, Showcase Landmarks, Dark Theme, and Deep Link passed.')


async def check_mobile(ev, wait):
    # 1. Initial mobile search drawer: showcase chips & '选点拍车' shortcut are in-bounds and hittable.
    mob_search = await ev("""(() => {
      const vw = window.innerWidth, vh = window.innerHeight;
      const chip = document.querySelector('.showcase-chip');
      const cr = chip.getBoundingClientRect();
      const quick = document.querySelector('.showcase-spot-btn');
      const qr = quick.getBoundingClientRect();
      return {
        overflow: document.documentElement.scrollWidth > vw,
        chipInBounds: cr.left >= 0 && cr.right <= vw && cr.top >= 0 && cr.bottom <= vh,
        chipHittable: chip.contains(document.elementFromPoint(cr.left + cr.width / 2, cr.top + cr.height / 2)),
        quickInBounds: qr.left >= 0 && qr.right <= vw && qr.top >= 0 && qr.bottom <= vh,
        quickHittable: quick.contains(document.elementFromPoint(qr.left + qr.width / 2, qr.top + qr.height / 2)),
      };
    })()""")
    assert not mob_search['overflow'] and mob_search['chipInBounds'] and mob_search['chipHittable'], mob_search
    assert mob_search['quickInBounds'] and mob_search['quickHittable'], mob_search

    # 2. Close search drawer -> top-right #spotter-toggle is in-bounds and directly hittable.
    await ev("document.querySelector('#search-toggle').click()")
    await wait("sidebar.hidden")
    mob_ctrl = await ev("""(() => {
      const vw = window.innerWidth, vh = window.innerHeight;
      const sb = document.querySelector('#spotter-toggle');
      const sr = sb.getBoundingClientRect();
      return {
        spotInBounds: sr.left >= 0 && sr.right <= vw && sr.top >= 0 && sr.bottom <= vh,
        spotHittable: sb.contains(document.elementFromPoint(sr.left + sr.width / 2, sr.top + sr.height / 2)),
      };
    })()""")
    assert mob_ctrl['spotInBounds'] and mob_ctrl['spotHittable'], mob_ctrl

    # 3. Clicking spotter toggle shows fully in-bounds pick banner with hittable GPS & Cancel buttons.
    await ev("document.querySelector('#spotter-toggle').click()")
    await wait("railSpotter.picking === true && sidebar.hidden")
    banner = await ev("""(() => {
      const b = document.querySelector('#spotter-pick-banner');
      const r = b.getBoundingClientRect();
      const gps = b.querySelector('.spotter-banner-btn');
      const gr = gps.getBoundingClientRect();
      return {
        inBounds: r.left >= 0 && r.right <= window.innerWidth && r.top >= 0 && r.bottom <= window.innerHeight,
        gpsHittable: gps.contains(document.elementFromPoint(gr.left + gr.width / 2, gr.top + gr.height / 2)),
      };
    })()""")
    assert banner['inBounds'] and banner['gpsHittable'], banner

    # 4. Open a real spotter location on mobile: bottom sheet sits above dock AND #spotter-toggle stays hittable.
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (14 * 3600 + 25 * 60) * 1000)")
    await ev("railSpotter.openSpot(121.35877, 31.08824, 150, {trackName: '春申所', focusView: true})")
    await wait("!!document.querySelector('#spotter-body .spotter-row') && !document.querySelector('.spotter-status')?.textContent.includes('正在扫描')")
    mob_panel = await ev("""(() => {
      const side = document.querySelector('#sidebar').getBoundingClientRect();
      const dock = document.querySelector('.catalog-dock').getBoundingClientRect();
      const sb = document.querySelector('#spotter-toggle');
      const sr = sb.getBoundingClientRect();
      const row = document.querySelector('#spotter-body .spotter-row-main');
      const jump = document.querySelector('#spotter-body .spotter-jump-next');
      const rr = row.getBoundingClientRect();
      const jr = jump ? jump.getBoundingClientRect() : null;
      return {
        overflow: document.documentElement.scrollWidth > window.innerWidth,
        aboveDock: side.bottom <= dock.top + 2,
        spotHittable: sb.contains(document.elementFromPoint(sr.left + sr.width / 2, sr.top + sr.height / 2)),
        rowHittable: row.contains(document.elementFromPoint(rr.left + 20, rr.top + rr.height / 2)),
        jumpHittable: !jr || jump.contains(document.elementFromPoint(jr.left + jr.width / 2, jr.top + jr.height / 2)),
      };
    })()""")
    assert not mob_panel['overflow'] and mob_panel['aboveDock'], mob_panel
    assert mob_panel['spotHittable'] and mob_panel['rowHittable'] and mob_panel['jumpHittable'], mob_panel
    print('Mobile (390x844) Railfan Spotter & Showcase Landmarks passed.')


async def main():
    port = sys.argv[1]
    # Also verify /llms.txt and /robots.txt are served cleanly at site root.
    llms_body = urllib.request.urlopen(f'http://127.0.0.1:{port}/llms.txt').read().decode('utf-8')
    robots_body = urllib.request.urlopen(f'http://127.0.0.1:{port}/robots.txt').read().decode('utf-8')
    assert '?spot=' in llms_body and 'RailLive' in llms_body
    assert 'llms.txt' in robots_body
    await drive(port, check_desktop, viewport=(1440, 900))
    await drive(port, check_mobile, viewport=(390, 844))


if __name__ == '__main__':
    asyncio.run(main())
