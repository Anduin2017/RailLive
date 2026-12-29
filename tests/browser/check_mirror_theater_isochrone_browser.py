"""End-to-end Headless Chrome tests for:
  #4 Split-Screen Diagram <-> 2m Map Mirror
  #5 Hub Dispatch Theater Mode (F) & 2m Curved Light Trails
  #6 Station Direct-Train Isochrone Reachability Wave
on desktop (1440x900) and mobile (390x844) viewports."""
import asyncio
import sys

from browser_driver import drive


async def check_desktop(ev, wait):
    try:
        await _run_desktop(ev, wait)
    finally:
        await ev("""(() => {
          localStorage.removeItem('rails.lightTrails');
          localStorage.removeItem('rails.theme');
          if (typeof theaterMode !== 'undefined') {
            theaterMode.setActive(false);
            theaterMode.setLightTrails(false, true);
          }
          if (typeof stationIsochrone !== 'undefined' && stationIsochrone.active) {
            stationIsochrone.close();
          }
          const dlg = document.querySelector('#line-diagram-dialog');
          if (dlg?.open) dlg.close();
        })()""")


async def _run_desktop(ev, wait):
    # 1. Theater Mode (F) + 2m Light Trails over Nanjing South at 14:25
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (14 * 3600 + 25 * 60) * 1000)")
    await ev("map.jumpTo({center: toMapCoordinates([118.7982, 31.9687]), zoom: 13.2}); true")
    await wait("regionLive.activeTrains().length > 0")

    await ev("theaterMode.setLightTrails(true, true);")
    await wait("Boolean(map.getSource('region-trails')) && map.getSource('region-trails')._data?.features?.length > 0")
    trail_count = await ev("map.getSource('region-trails')._data.features.length")
    assert trail_count >= 3, trail_count
    # Light theme uses vivid class-colored trail cores instead of washed-out white
    light_trail_color = await ev("map.getPaintProperty('region-trails-core', 'line-color')")
    assert light_trail_color != '#fff7e6', light_trail_color

    # Press F to enter Theater Mode
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'f', bubbles: true, cancelable: true}))")
    await wait("document.body.classList.contains('theater-mode') && !document.querySelector('#theater-hud').hidden")
    hud_info = await ev("""(() => ({
      clock: document.querySelector('.theater-clock').textContent,
      count: document.querySelector('.theater-count').textContent,
      trailsPressed: document.querySelector('#theater-trails-btn').getAttribute('aria-pressed'),
      sidebarDisplay: getComputedStyle(document.querySelector('#sidebar')).display,
    }))()""")
    assert hud_info['trailsPressed'] == 'true' and hud_info['sidebarDisplay'] == 'none', hud_info
    assert '视野内' in hud_info['count'], hud_info

    # Speed cycle inside Theater HUD
    await ev("document.querySelector('#theater-speed-btn').click()")
    assert await ev("document.querySelector('#theater-speed-btn').textContent === '4×'")

    # Selecting a trip while in Theater Mode automatically exits Theater Mode so #sidebar is visible
    await ev("""(async () => {
      const h = await get('/api/search?q=G1');
      const tr = h.trains.find(t => t.number === 'G1') || h.trains[0];
      await showTrip(tr.id);
    })()""")
    await wait("!document.body.classList.contains('theater-mode') && getComputedStyle(document.querySelector('#sidebar')).display !== 'none' && !!document.querySelector('#open-trip-diagram')")

    # Re-enter Theater Mode and verify Escape exits cleanly
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'f', bubbles: true, cancelable: true}))")
    await wait("document.body.classList.contains('theater-mode') && !document.querySelector('#theater-hud').hidden")
    await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}))")
    await wait("!document.body.classList.contains('theater-mode') && document.querySelector('#theater-hud').hidden")
    await ev("theaterMode.setLightTrails(false, true); liveTimeline.jump(liveTimeline.time());")

    # 2. Split-Screen Running Diagram <-> 2m Map Mirror
    await ev("showLine('京沪高速线'); true")
    await wait("!!document.querySelector('#open-line-diagram')")
    await ev("document.querySelector('#open-line-diagram').click()")
    await wait("lineDiagram.isOpen && lineDiagram.data && lineDiagram.data.trains.length > 50")

    await ev("document.querySelector('#diagram-split-btn').click()")
    await asyncio.sleep(0.2)
    await wait("lineDiagramMirror.isSplit && document.body.classList.contains('diagram-split-open')")
    assert await ev("document.querySelector('#diagram-split-btn').getAttribute('aria-pressed') === 'true'")
    assert await ev("!document.querySelector('#diagram-mirror-sync').hidden")
    split_rect = await ev("(() => { const r = document.querySelector('#line-diagram-dialog').getBoundingClientRect(); return {top: r.top, bottom: r.bottom, width: r.width, height: r.height}; })()")
    assert split_rect['top'] >= 350 and split_rect['width'] >= 1400, split_rect

    # Hover inside the diagram plot area -> map crosshair marker appears & clock jumps!
    before_hover_ms = await ev("liveTimeline.time()")
    hover_state = await ev("""(() => {
      const c = document.querySelector('.diagram-canvas');
      const r = c.getBoundingClientRect();
      c.dispatchEvent(new PointerEvent('pointermove', {
        bubbles: true, cancelable: true, pointerId: 1,
        clientX: r.left + r.width * 0.45,
        clientY: r.top + r.height * 0.50
      }));
      return {
        hasMarker: Boolean(document.querySelector('.diagram-mirror-marker')),
        tagText: document.querySelector('.diagram-mirror-tag')?.textContent || '',
        hoverKm: lineDiagramMirror.hoverState?.km ?? null,
      };
    })()""")
    assert hover_state['hasMarker'] and hover_state['tagText'] and hover_state['hoverKm'] is not None, hover_state
    await asyncio.sleep(0.15)
    after_hover_ms = await ev("liveTimeline.time()")
    assert after_hover_ms != before_hover_ms, (before_hover_ms, after_hover_ms)

    # Close split diagram -> cleans up marker & split body class
    await ev("document.querySelector('#line-diagram-dialog').close()")
    await wait("!lineDiagram.isOpen && !document.body.classList.contains('diagram-split-open')")
    assert await ev("!document.querySelector('.diagram-mirror-marker')")

    # 3. Station Direct-Train Isochrone Reachability Wave via unified "通达范围" tab (Lhasa -> super fast!)
    await ev("""(async () => {
      const hits = await get('/api/search?q=拉萨');
      const st = hits.stations.find(s => s.name === '拉萨') || hits.stations[0];
      await showStation(st.id);
    })()""")
    await wait("!!document.querySelector('[data-station-tab=reach]')")
    await ev("document.querySelector('[data-station-tab=reach]').click()")
    await wait("!document.querySelector('#isochrone-panel').hidden && stationIsochrone.state?.complete === true")

    iso_4h = await ev("""(() => ({
      title: document.querySelector('.iso-title').textContent,
      progress: document.querySelector('.iso-progress').textContent,
      summary: document.querySelector('.iso-summary').textContent,
      srcFeatures: map.getSource('station-isochrone')?._data?.features?.length || 0,
      isoOpenClass: document.body.classList.contains('isochrone-open'),
      isInline: document.querySelector('#isochrone-panel').classList.contains('isochrone-inline'),
    }))()""")
    assert '拉萨' in iso_4h['title'] and iso_4h['srcFeatures'] >= 5, iso_4h
    assert iso_4h['isoOpenClass'] and iso_4h['isInline'], iso_4h

    # Slide to Full Direct (13) -> unlocks overnight long-distance stations (Xining, Beijing West, etc.)!
    await ev("""(() => {
      const rng = document.querySelector('#iso-hours-range');
      rng.value = '13';
      rng.dispatchEvent(new Event('input', {bubbles: true}));
    })()""")
    iso_all = await ev("""(() => ({
      hoursText: document.querySelector('.iso-hours-val').textContent,
      srcFeatures: map.getSource('station-isochrone')?._data?.features?.length || 0,
    }))()""")
    assert iso_all['hoursText'] == '全直达' and iso_all['srcFeatures'] > iso_4h['srcFeatures'], (iso_4h, iso_all)

    # Switching away from 通达范围 tab -> removes isochrone layers cleanly!
    await ev("document.querySelector('[data-station-tab=info]').click()")
    await wait("!stationIsochrone.active")
    assert await ev("!map.getSource('station-isochrone')")

    print('Desktop Mirror + Theater/LightTrails + Station Isochrone passed.')


async def check_mobile(ev, wait):
    try:
        await ev("if (document.querySelector('#live-clock').hidden) document.querySelector('#live-toggle').click()")
        await wait("!document.querySelector('#live-clock').hidden")
        # Open Theater Mode via #live-theater-btn on 390x844 mobile
        await ev("document.querySelector('#live-theater-btn').click()")
        await wait("document.body.classList.contains('theater-mode') && !document.querySelector('#theater-hud').hidden")
        mob = await ev("""(() => {
          const hud = document.querySelector('#theater-hud').getBoundingClientRect();
          return {
            overflowX: document.documentElement.scrollWidth > window.innerWidth,
            hudRightOk: hud.right <= window.innerWidth + 1,
          };
        })()""")
        assert not mob['overflowX'] and mob['hudRightOk'], mob
        await ev("document.querySelector('#theater-exit-btn').click()")
        await wait("!document.body.classList.contains('theater-mode')")

        # Verify Mobile 390x844 Split-Screen Mirror keeps inspector footer readable and 0 horizontal overflow
        await ev("""(async () => {
          const h = await get('/api/search?q=G1');
          const tr = h.trains.find(t => t.number === 'G1') || h.trains[0];
          await showTrip(tr.id);
        })()""")
        await wait("!!document.querySelector('#open-trip-diagram')")
        await ev("document.querySelector('#open-trip-diagram').click()")
        await wait("lineDiagram.isOpen && lineDiagram.data && lineDiagram.data.trains.length > 50")
        await ev("document.querySelector('#diagram-split-btn').click()")
        await asyncio.sleep(0.2)
        await wait("lineDiagramMirror.isSplit && document.body.classList.contains('diagram-split-open')")
        mob_split = await ev("""(() => {
          const insp = document.querySelector('.diagram-insp-main');
          return {
            overflowX: document.documentElement.scrollWidth > window.innerWidth,
            inspMainHeight: insp ? Math.round(insp.getBoundingClientRect().height) : 0,
            inspText: insp ? insp.textContent.trim() : '',
          };
        })()""")
        assert not mob_split['overflowX'] and mob_split['inspMainHeight'] >= 14 and 'G1' in mob_split['inspText'], mob_split
        await ev("document.querySelector('#line-diagram-dialog').close()")
        await wait("!lineDiagram.isOpen")
        print('Mobile (390x844) Theater HUD & Split-Screen Mirror layout passed.')
    finally:
        await ev("""(() => {
          if (typeof theaterMode !== 'undefined') theaterMode.setActive(false);
          const dlg = document.querySelector('#line-diagram-dialog');
          if (dlg?.open) dlg.close();
        })()""")


async def main():
    port = sys.argv[1]
    await drive(port, check_desktop, viewport=(1440, 900))
    await drive(port, check_mobile, viewport=(390, 844))


if __name__ == '__main__':
    asyncio.run(main())
