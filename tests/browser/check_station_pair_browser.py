"""End-to-end Headless Chrome tests for Station-to-Station (A -> B) Direct Train Search
and Multi-Corridor On-Map Comparison on desktop (1440x900) and mobile (390x844)."""
import asyncio
import sys

from browser_driver import drive


async def check_desktop(ev, wait):
    try:
        await _run_desktop(ev, wait)
    finally:
        await ev("""(() => {
          localStorage.removeItem('rails.theme');
          if (typeof stationPair !== 'undefined' && stationPair.active) stationPair.clear();
          clearMapSelection();
        })()""")


async def _run_desktop(ev, wait):
    # 0. Home dual-box Origin/Destination picker with live autocomplete + auto-focus + auto-submit
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + 10 * 3600 * 1000)")
    await ev("document.querySelector('[data-search-mode=pair]').click()")
    await wait("document.querySelector('#sidebar').dataset.searchMode === 'pair' && !document.querySelector('#pair-home-picker').hidden && document.querySelector('#search').hidden")
    assert await ev("document.querySelectorAll('.pair-preset-chip').length >= 3")

    # Test map click-to-pick mode activation & Escape cancel
    await ev("document.querySelector('#home-pair-from-pin').click()")
    await wait("stationPairPicker.picking === 'from' && !document.querySelector('#pair-pick-banner').hidden")
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}))")
    await wait("!stationPairPicker.picking && document.querySelector('#pair-pick-banner').hidden")

    # Type '南京南' in origin -> select via keyboard Enter -> auto-focuses destination box!
    await ev("""(() => {
      const inp = document.querySelector('#home-pair-from');
      inp.focus();
      inp.value = '南京南';
      inp.dispatchEvent(new Event('input', {bubbles: true}));
    })()""")
    await wait("document.querySelectorAll('#pair-home-picker .pair-dual-option').length >= 1")
    await ev("""(() => {
      const inp = document.querySelector('#home-pair-from');
      inp.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}));
    })()""")
    assert await ev("document.activeElement?.id === 'home-pair-to'")

    # Type '成都东' in destination -> click candidate -> auto-submits immediately!
    await ev("""(() => {
      const inp = document.querySelector('#home-pair-to');
      inp.value = '成都东';
      inp.dispatchEvent(new Event('input', {bubbles: true}));
    })()""")
    await wait("document.querySelectorAll('#pair-home-picker .pair-dual-option').length >= 1")
    await ev("""(() => {
      const opt = [...document.querySelectorAll('#pair-home-picker .pair-dual-option')].find(b => b.textContent.includes('成都东'));
      opt.click();
    })()""")
    await wait("typeof stationPair !== 'undefined' && stationPair.active && stationPair.state && !stationPair.state.scanning && stationPair.state.corridors.length >= 2")

    nkh_icw = await ev("""(() => ({
      title: document.querySelector('#panel h2')?.textContent || '',
      trainCount: stationPair.state.trains.length,
      corridorCount: stationPair.state.corridors.length,
      corridorLabels: stationPair.state.corridors.map(c => c.label),
      routeFeatures: map.getSource('station-pair-routes')?._data?.features?.length || 0,
      endpointFeatures: map.getSource('station-pair-endpoints')?._data?.features?.length || 0,
      rowCount: document.querySelectorAll('.pair-row').length,
      url: location.search,
    }))()""")
    assert nkh_icw['title'] == '南京南 → 成都东', nkh_icw
    assert nkh_icw['trainCount'] >= 5 and nkh_icw['rowCount'] == nkh_icw['trainCount'], nkh_icw
    assert nkh_icw['corridorCount'] >= 2 and nkh_icw['routeFeatures'] == nkh_icw['corridorCount'], nkh_icw
    assert nkh_icw['endpointFeatures'] == 2, nkh_icw
    assert 'from=' in nkh_icw['url'] and 'to=' in nkh_icw['url'], nkh_icw

    # 1b. In-place '改起止' editor inside result panel switches destination to 重庆北 cleanly
    await ev("document.querySelector('#pair-edit-btn').click()")
    await wait("Boolean(document.querySelector('#result-pair-to')) && document.querySelector('#result-pair-from').value === '南京南'")
    await ev("""(() => {
      const inp = document.querySelector('#result-pair-to');
      inp.focus();
      inp.value = '重庆北';
      inp.dispatchEvent(new Event('input', {bubbles: true}));
    })()""")
    await wait("document.querySelectorAll('.pair-result-editor .pair-dual-option').length >= 1")
    await ev("""(() => {
      const opt = [...document.querySelectorAll('.pair-result-editor .pair-dual-option')].find(b => b.textContent.includes('重庆北'));
      opt.click();
    })()""")
    await wait("stationPair.active && stationPair.state?.to?.name === '重庆北' && !stationPair.state.scanning")
    assert await ev("document.querySelector('#panel h2')?.textContent") == '南京南 → 重庆北'

    # Return to '南京南 成都东' via single search box pair query to verify text-shortcut path too
    await ev("document.querySelector('#search-toggle').click()")
    await wait("document.querySelector('#sidebar').dataset.searchMode === 'single'")
    await ev("""(() => {
      const q = document.querySelector('#query');
      q.value = '南京南 成都东';
      document.querySelector('#search').dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
    })()""")
    await wait("stationPair.active && stationPair.state?.to?.name === '成都东' && !stationPair.state.scanning && stationPair.state.corridors.length >= 2")

    # 2. Click first corridor card -> filters train list & dims non-selected corridors on map
    await ev("document.querySelector('.pair-corridor-card').click()")
    filtered = await ev("""(() => ({
      pressed: document.querySelector('.pair-corridor-card').getAttribute('aria-pressed'),
      rowCount: document.querySelectorAll('.pair-row').length,
      hasClear: Boolean(document.querySelector('.pair-clear-corridor')),
      dimmedCount: (map.getSource('station-pair-routes')?._data?.features || []).filter(f => f.properties.dimmed).length,
    }))()""")
    assert filtered['pressed'] == 'true' and filtered['hasClear'], filtered
    assert 0 < filtered['rowCount'] < nkh_icw['rowCount'], filtered
    assert filtered['dimmedCount'] == nkh_icw['corridorCount'] - 1, filtered

    # Clear corridor filter -> all trains return
    await ev("document.querySelector('.pair-clear-corridor').click()")
    assert await ev("document.querySelectorAll('.pair-row').length") == nkh_icw['rowCount']

    # 3. Sort by duration -> first row is the fastest direct train
    await ev("""(() => {
      const btn = [...document.querySelectorAll('.pair-sort-group .pair-chip')].find(b => b.textContent.includes('耗时'));
      btn.click();
    })()""")
    fastest_check = await ev("""(() => {
      const firstId = document.querySelector('.pair-row')?.dataset.tripId;
      const minDur = Math.min(...stationPair.state.trains.map(t => t.durationSec));
      const firstTr = stationPair.state.trains.find(t => t.id === firstId);
      return {firstDur: firstTr?.durationSec, minDur};
    })()""")
    assert fastest_check['firstDur'] == fastest_check['minDur'], fastest_check

    # 4. Swap direction -> "成都东 → 南京南"
    await ev("document.querySelector('#pair-swap-btn').click()")
    await wait("stationPair.active && stationPair.state?.from?.name === '成都东' && !stationPair.state.scanning")
    assert await ev("document.querySelector('#panel h2')?.textContent") == '成都东 → 南京南'

    # 5. Click first train row -> opens showTrip and clears station-pair map layers cleanly
    await ev("document.querySelector('.pair-row').click()")
    await wait("!stationPair.active && !map.getSource('station-pair-routes') && Boolean(document.querySelector('#open-trip-diagram') || document.querySelector('.journey-card'))")

    # 6. Station Card inline destination picker: Beijing South -> Shanghai Hongqiao
    await ev("showStation('VNP'); true")
    await wait("Boolean(document.querySelector('#open-station-pair'))")
    await ev("document.querySelector('#open-station-pair').click()")
    await wait("Boolean(document.querySelector('#station-pair-dest-input')) && !document.querySelector('.pair-inline-picker').hidden")
    await ev("""(() => {
      const inp = document.querySelector('#station-pair-dest-input');
      inp.value = '上海虹桥';
      inp.dispatchEvent(new Event('input', {bubbles: true}));
    })()""")
    await wait("document.querySelectorAll('.pair-inline-option').length >= 1")
    await ev("""(() => {
      const opt = [...document.querySelectorAll('.pair-inline-option')].find(b => b.textContent.includes('上海虹桥'));
      opt.click();
    })()""")
    await wait("stationPair.active && stationPair.state?.from?.name === '北京南' && stationPair.state?.to?.name === '上海虹桥' && !stationPair.state.scanning")
    vnp_aoh = await ev("""(() => ({
      count: stationPair.state.trains.length,
      corridors: stationPair.state.corridors.length,
      routes: map.getSource('station-pair-routes')?._data?.features?.length || 0,
    }))()""")
    assert vnp_aoh['count'] >= 20 and vnp_aoh['corridors'] >= 1 and vnp_aoh['routes'] >= 1, vnp_aoh

    # 7. Zero-direct station pair shows sibling station suggestions (e.g. Beijing North -> Shanghai Hongqiao)
    await ev("stationPair.openByNames('北京北', '上海虹桥', {explicit: true, arrow: true, dateStr: '2026-12-28'}); true")
    await wait("stationPair.active && stationPair.state?.from?.name === '北京北' && stationPair.state?.to?.name === '上海虹桥'")
    sibling_info = await ev("""(() => ({
      emptyMsg: document.querySelector('.pair-empty-msg')?.textContent || '',
      siblingCount: document.querySelectorAll('.pair-sibling-chip').length,
    }))()""")
    assert '暂无' in sibling_info['emptyMsg'] or '无直达' in sibling_info['emptyMsg'], sibling_info
    assert sibling_info['siblingCount'] >= 1, sibling_info

    # 8. Standard non-pair search still works seamlessly (no regression)
    await ev("""(() => {
      const q = document.querySelector('#query');
      q.value = '京沪高速线';
      document.querySelector('#search').dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
    })()""")
    await wait("!stationPair.active && document.querySelector('#panel h2')?.textContent?.includes('京沪高速线')")

    print('Desktop Station-to-Station A->B direct & multi-corridor tests passed.')


async def check_mobile(ev, wait):
    try:
        await ev("themeControl.setPreference('dark'); true")
        # Verify home dual picker & autocomplete on 390x844 mobile dark + map-pick auto-folds sidebar
        await ev("document.querySelector('[data-search-mode=pair]').click()")
        await wait("!document.querySelector('#pair-home-picker').hidden")
        await ev("""(() => {
          const inp = document.querySelector('#home-pair-from');
          inp.focus();
          inp.value = '南京';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        await wait("document.querySelectorAll('#pair-home-picker .pair-dual-option').length >= 2")
        picker_mob = await ev("""(() => ({
          overflowX: document.documentElement.scrollWidth > window.innerWidth,
          options: document.querySelectorAll('#pair-home-picker .pair-dual-option').length,
        }))()""")
        assert not picker_mob['overflowX'] and picker_mob['options'] >= 2, picker_mob

        # Mobile map-pick automatically folds sidebar so user can tap the map, then Escape restores sidebar
        await ev("document.querySelector('#home-pair-from-pin').click()")
        await wait("stationPairPicker.picking === 'from' && document.querySelector('#sidebar').hidden")
        await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}))")
        await wait("!stationPairPicker.picking && !document.querySelector('#sidebar').hidden")

        await ev("stationPair.openByNames('南京南', '成都东', {explicit: true, arrow: true, dateStr: '2026-12-28'}); true")
        await wait("stationPair.active && stationPair.state && !stationPair.state.scanning && stationPair.state.corridors.length >= 2")
        await asyncio.sleep(0.25)
        mob = await ev("""(() => ({
          overflowX: document.documentElement.scrollWidth > window.innerWidth,
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
          corridors: document.querySelectorAll('.pair-corridor-card').length,
          rows: document.querySelectorAll('.pair-row').length,
          theme: document.documentElement.dataset.theme,
        }))()""")
        assert not mob['overflowX'], mob
        assert mob['corridors'] >= 2 and mob['rows'] >= 5 and mob['theme'] == 'dark', mob
        print('Mobile Station-to-Station A->B dark theme & overflow check passed.')
    finally:
        await ev("localStorage.removeItem('rails.theme'); clearMapSelection();")


async def check_deeplink(ev, wait):
    await wait("typeof stationPair !== 'undefined' && stationPair.active && stationPair.state && !stationPair.state.scanning && stationPair.state.corridors.length >= 2")
    info = await ev("""(() => ({
      title: document.querySelector('#panel h2')?.textContent || '',
      dateVal: document.querySelector('#pair-date-input')?.value || '',
      corridors: stationPair.state.corridors.length,
    }))()""")
    assert info['title'] == '南京南 → 成都东' and info['dateVal'] == '2026-12-28' and info['corridors'] >= 2, info
    print('Deep link ?from=南京南&to=成都东&date=2026-12-28 passed.')


if __name__ == '__main__':
    base = sys.argv[1]
    asyncio.run(drive(base, check_desktop, viewport=(1440, 900)))
    asyncio.run(drive(base, check_mobile, viewport=(390, 844)))
    asyncio.run(drive(f'{base}/?from=%E5%8D%97%E4%BA%AC%E5%8D%97&to=%E6%88%90%E9%83%BD%E4%B8%9C&date=2026-12-28', check_deeplink, viewport=(1440, 900)))
