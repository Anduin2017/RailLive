"""Verify local favorites, recent history, global keyboard shortcuts, and trip-to-diagram highlighting."""
import asyncio
import sys

from browser_driver import drive


async def scenario(ev, wait):
    # Clean localStorage so landing state is deterministic.
    await ev("""(() => {
      localStorage.removeItem('rails.favorites.v1');
      localStorage.removeItem('rails.recent.v1');
      localStorage.removeItem('rails.theme');
      quickAccess.install();
    })()""")
    try:
        await _run_scenario(ev, wait)
    finally:
        await ev("""(() => {
          localStorage.removeItem('rails.favorites.v1');
          localStorage.removeItem('rails.recent.v1');
          localStorage.removeItem('rails.theme');
          if (typeof themeControl !== 'undefined') themeControl.setPreference?.('auto');
        })()""")


async def _run_scenario(ev, wait):

    # 1. Brand-new visitor sees ZERO quick-access bloat (strip stays hidden).
    hidden_initially = await ev("document.querySelector('#quick-access-strip').hidden")
    assert hidden_initially is True, 'Quick access strip must remain hidden when empty'

    # 2. Open G1 (北京南 → 上海虹桥) on 2026-12-28 14:25, verify Favorite button & Trip -> Line Diagram button.
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (14 * 3600 + 25 * 60) * 1000)")
    await ev("search('G1')")
    await wait("document.querySelector('#panel h2')?.textContent?.includes('G1') || document.querySelectorAll('#panel .result').length > 0")
    await ev("""(() => {
      const btn = [...document.querySelectorAll('#panel .result')].find(b => b.textContent.includes('北京南') && b.textContent.includes('上海虹桥'));
      if (btn) btn.click();
    })()""")
    await wait("!!document.querySelector('#open-trip-diagram') && !!document.querySelector('.fav-toggle')")

    trip_state = await ev("""(() => {
      const btn = document.querySelector('#open-trip-diagram');
      const fav = document.querySelector('.fav-toggle');
      const share = document.querySelector('.share-link');
      return {
        lineName: btn?.dataset.tripDiagramLine,
        btnText: btn?.textContent?.trim(),
        favPressed: fav?.getAttribute('aria-pressed'),
        favText: fav?.textContent?.trim(),
        hasShare: Boolean(share),
        recentCount: quickAccess.recent.length,
      };
    })()""")
    assert trip_state['lineName'] == '京沪高速线', trip_state
    assert trip_state['favPressed'] == 'false', trip_state
    assert trip_state['hasShare'] is True, trip_state
    assert trip_state['recentCount'] >= 1, trip_state

    # 3. Click Favorite toggle -> becomes starred & persists in localStorage.
    await ev("document.querySelector('.fav-toggle').click()")
    fav_after = await ev("""(() => ({
      pressed: document.querySelector('.fav-toggle')?.getAttribute('aria-pressed'),
      text: document.querySelector('.fav-toggle')?.textContent?.trim(),
      count: quickAccess.favorites.length,
      stored: JSON.parse(localStorage.getItem('rails.favorites.v1') || '[]').length,
    }))()""")
    assert fav_after['pressed'] == 'true' and fav_after['count'] == 1 and fav_after['stored'] == 1, fav_after

    # 4. Click '查看本线运行图 · 京沪高速线' -> opens diagram with G1 auto-pinned & highlighted!
    await ev("document.querySelector('#open-trip-diagram').click()")
    await wait("lineDiagram.isOpen && !!lineDiagram.data && document.querySelector('.diagram-loading')?.hidden")
    diag_state = await ev("""(() => {
      const pinned = lineDiagram.pinnedKey;
      const tr = lineDiagram.data.trains.find(t => t.key === pinned);
      return {
        pinned,
        trainNum: tr?.displayNumber,
        dirFilter: lineDiagram.view.dirFilter,
        title: document.querySelector('#line-diagram-title')?.textContent?.trim(),
        inspText: document.querySelector('.diagram-inspector')?.textContent?.trim(),
      };
    })()""")
    assert diag_state['pinned'], diag_state
    assert 'G1' in (diag_state['trainNum'] or ''), diag_state
    assert diag_state['dirFilter'] == 'down', diag_state
    assert '京沪高速线' in (diag_state['title'] or ''), diag_state
    assert 'G1' in (diag_state['inspText'] or ''), diag_state

    # Close diagram -> underlying G1 trip panel remains intact!
    await ev("document.querySelector('#line-diagram-dialog .catalog-close').click()")
    await wait("!lineDiagram.isOpen")
    still_g1 = await ev("document.querySelector('#panel h2')?.textContent?.trim()")
    assert still_g1 == 'G1', still_g1

    # 5. Also open a station (北京南) to populate recent list alongside favorite G1.
    await ev("showStation('VNP')")
    await wait("document.querySelector('#panel h2')?.textContent?.trim() === '北京南'")

    # 6. Click search toggle -> quick-access strip shows Favorite G1 AND Recent 北京南 (not duplicated).
    await ev("document.querySelector('#search-toggle').click()")
    await wait("document.querySelector('#sidebar')?.dataset.window === 'search' && !document.querySelector('#quick-access-strip').hidden")
    strip_state = await ev("""(() => {
      const strip = document.querySelector('#quick-access-strip');
      const chips = [...strip.querySelectorAll('.quick-chip')].map(c => ({
        kind: c.dataset.quickKind,
        label: c.querySelector('.quick-chip-label')?.textContent?.trim(),
      }));
      return {hidden: strip.hidden, text: strip.textContent, chips};
    })()""")
    assert not strip_state['hidden'], strip_state
    assert {'kind': 'train', 'label': 'G1'} in strip_state['chips'], strip_state
    assert {'kind': 'station', 'label': '北京南'} in strip_state['chips'], strip_state
    # G1 is in Favorites, so it should NOT be duplicated in Recent.
    g1_chips = [c for c in strip_state['chips'] if c['label'] == 'G1']
    assert len(g1_chips) == 1, strip_state

    # 7. Verify global keyboard shortcuts (blur search first!).
    await ev("document.querySelector('#query').blur()")

    # Press 't' -> toggles dark theme
    theme_before = await ev("document.documentElement.dataset.theme")
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 't', bubbles: true, cancelable: true}))")
    theme_after = await ev("document.documentElement.dataset.theme")
    assert theme_before != theme_after, (theme_before, theme_after)

    # Press 'h' -> toggles showTrains off then back on
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'h', bubbles: true, cancelable: true}))")
    assert await ev("document.querySelector('#map-show-trains').checked === false")
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'h', bubbles: true, cancelable: true}))")
    assert await ev("document.querySelector('#map-show-trains').checked === true")

    # Press ']' -> steps timeline forward by 5 minutes
    t0 = await ev("liveTimeline.time()")
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: ']', bubbles: true, cancelable: true}))")
    t1 = await ev("liveTimeline.time()")
    assert 295000 <= (t1 - t0) <= 305000, (t0, t1)

    # Press '?' -> opens About panel with shortcuts section
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: '?', shiftKey: true, bubbles: true, cancelable: true}))")
    await wait("document.querySelector('#sidebar')?.dataset.window === 'about'")
    assert await ev("!!document.querySelector('#about-shortcuts')")

    # Press 'Escape' -> closes About panel
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}))")
    await wait("document.querySelector('#sidebar')?.dataset.window === 'closed'")

    # Press '/' -> opens Search panel and focuses #query
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: '/', bubbles: true, cancelable: true}))")
    await wait("document.querySelector('#sidebar')?.dataset.window === 'search'")
    assert await ev("document.activeElement === document.querySelector('#query')")

    # Typing 't' while #query is focused MUST NOT toggle theme!
    theme_locked = await ev("document.documentElement.dataset.theme")
    await ev("document.querySelector('#query').dispatchEvent(new KeyboardEvent('keydown', {key: 't', bubbles: true, cancelable: true}))")
    assert await ev("document.documentElement.dataset.theme") == theme_locked

    # Clicking favorite chip 'G1' jumps straight back to G1!
    await ev("document.querySelector('.quick-chip[data-quick-kind=\"train\"]').click()")
    await wait("document.querySelector('#panel h2')?.textContent?.trim() === 'G1'")

    # 8. Stress-check edge cases:
    # 8a. Sharing from a trip-opened diagram must NOT pollute the copied URL with ?train= and must keep ?train= intact behind modal.
    await ev("window.__copiedShare = ''; Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async s => { window.__copiedShare = s; }}});")
    await ev("document.querySelector('#open-trip-diagram').click()")
    await wait("lineDiagram.isOpen && !!lineDiagram.data && document.querySelector('.diagram-loading')?.hidden")
    await ev("[...document.querySelectorAll('.diagram-hdr-btn')].find(b => b.textContent.trim() === '分享').click()")
    await wait("Boolean(window.__copiedShare)")
    share_check = await ev("""(() => {
      const copied = new URL(window.__copiedShare);
      const current = new URL(location.href);
      return {
        copiedHasTrain: copied.searchParams.has('train'),
        copiedLine: copied.searchParams.get('line'),
        copiedDiagram: copied.searchParams.get('diagram'),
        currentTrain: current.searchParams.get('train'),
      };
    })()""")
    assert not share_check['copiedHasTrain'], share_check
    assert share_check['copiedLine'] == '京沪高速线' and share_check['copiedDiagram'] == '1', share_check
    assert share_check['currentTrain'] == 'G1', share_check
    await ev("document.querySelector('#line-diagram-dialog .catalog-close').click()")
    await wait("!lineDiagram.isOpen")

    # 8b. Stale favorite ID (simulating future timetable rollover) falls back gracefully to search(label) instead of 404 error!
    await ev("""(() => {
      localStorage.setItem('rails.favorites.v1', JSON.stringify([{kind: 'train', id: 'EXPIRED_TRIP_999', label: 'G1', sub: '北京南 → 上海虹桥'}]));
      quickAccess.install();
      document.querySelector('#search-toggle').click();
    })()""")
    await wait("!!document.querySelector('.quick-chip[data-quick-id=\"EXPIRED_TRIP_999\"]')")
    await ev("document.querySelector('.quick-chip[data-quick-id=\"EXPIRED_TRIP_999\"]').click()")
    await wait("document.querySelectorAll('#panel .result').length > 0 || document.querySelector('#panel h2')?.textContent?.includes('G1')")
    panel_txt = await ev("document.querySelector('#panel')?.textContent || ''")
    assert '读取失败' not in panel_txt, panel_txt

    # 8c. Shortcuts still work when timeline range slider (#live-range) has focus!
    await ev("document.querySelector('#live-toggle').click()")
    await wait("!document.querySelector('#live-clock').hidden")
    await ev("document.querySelector('#live-range').focus()")
    theme_r0 = await ev("document.documentElement.dataset.theme")
    await ev("document.querySelector('#live-range').dispatchEvent(new KeyboardEvent('keydown', {key: 't', bubbles: true, cancelable: true}))")
    assert await ev("document.documentElement.dataset.theme") != theme_r0

    print('QUICK ACCESS + SHORTCUTS + TRIP DIAGRAM BROWSER OK')


if __name__ == '__main__':
    asyncio.run(drive(sys.argv[1], scenario, viewport=(1440, 900)))
