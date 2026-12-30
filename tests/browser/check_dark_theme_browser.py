"""Verify Dark Theme toggling, persistence, Mapbox vector re-styling, basemap round-trip, and mobile layout."""
import asyncio
import sys

from browser_driver import drive


async def check_desktop(ev, wait):
    # 1. Default Headless Chrome (no dark OS preference) resolves auto -> light cleanly.
    initial = await ev("""({
        theme: document.documentElement.dataset.theme,
        pref: document.documentElement.dataset.themePref,
        bg: map.getPaintProperty('background', 'background-color'),
        hsr: map.getPaintProperty('osm_rail_hsr_surface', 'line-color'),
        pressed: document.querySelector('#theme-toggle').getAttribute('aria-pressed'),
    })""")
    assert initial['theme'] == 'light' and initial['pref'] == 'auto', initial
    assert initial['pressed'] == 'false', initial

    # 2. One-click quick toggle switches UI + Mapbox layers + meta theme-color to dark immediately.
    await ev("document.querySelector('#theme-toggle').click()")
    dark_state = await ev("""({
        theme: document.documentElement.dataset.theme,
        pref: document.documentElement.dataset.themePref,
        stored: localStorage.getItem('rails.theme'),
        meta: document.querySelector('meta[name="theme-color"]').getAttribute('content'),
        bg: map.getPaintProperty('background', 'background-color'),
        ocean: map.getPaintProperty('ocean', 'fill-color'),
        hsr: map.getPaintProperty('osm_rail_hsr_surface', 'line-color'),
        stationHalo: map.getPaintProperty('station-pax-01-LT-name', 'text-halo-color'),
        sidebarBg: getComputedStyle(document.querySelector('#sidebar')).backgroundColor,
        pressed: document.querySelector('#theme-toggle').getAttribute('aria-pressed'),
    })""")
    assert dark_state['theme'] == 'dark' and dark_state['pref'] == 'dark', dark_state
    assert dark_state['stored'] == 'dark' and dark_state['meta'] == '#0d131a', dark_state
    assert dark_state['bg'] == '#0d131a' and dark_state['ocean'] == '#08111d', dark_state
    assert dark_state['hsr'] == '#ff4d2e' and dark_state['pressed'] == 'true', dark_state
    assert '13, 19, 26' in str(dark_state['stationHalo']), dark_state
    assert dark_state['sidebarBg'] == 'rgb(20, 29, 38)', dark_state

    # 3. Simple -> Fast basemap round-trip must preserve dark scenery colors.
    await ev("document.querySelector('#blank-basemap').click()")
    await wait("!map.getSource('scenery')")
    await ev("document.querySelector('#fast-basemap').click()")
    await wait("!!map.getSource('scenery')")
    assert await ev("map.getPaintProperty('ocean', 'fill-color') === '#08111d'")
    assert await ev("map.getPaintProperty('background', 'background-color') === '#0d131a'")

    # 4. Dynamic train & station layers (trip-line, selected-train-caption, selected-station-name) adopt dark palette.
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-29') + 36000 * 1000)")
    await ev("query.value = 'G1006'; form.requestSubmit()")
    await wait("panel.querySelector('h2')?.textContent.includes('G1006') && !!map.getLayer('selected-train-caption')")
    train_dark = await ev("""({
        tripLine: map.getPaintProperty('trip-line', 'line-color'),
        captionColor: map.getPaintProperty('selected-train-caption', 'text-color'),
        captionHalo: map.getPaintProperty('selected-train-caption', 'text-halo-color'),
        regionHalo: map.getLayer('region-label') ? map.getPaintProperty('region-label', 'text-halo-color') : null,
    })""")
    assert '#b07cff' in str(train_dark['tripLine']), train_dark
    assert train_dark['captionColor'] == '#f5ecff', train_dark
    assert '10, 15, 22' in str(train_dark['captionHalo']), train_dark

    # 5. Settings dialog 3-way selector stays synchronized and switches cleanly back to light and dark.
    await ev("document.querySelector('#open-map-settings').click()")
    assert await ev("document.querySelector('[data-theme-option=dark]').getAttribute('aria-pressed') === 'true'")
    await ev("document.querySelector('[data-theme-option=light]').click()")
    assert await ev("document.documentElement.dataset.theme === 'light' && map.getPaintProperty('background', 'background-color') === '#f8f4f0'")
    await ev("document.querySelector('[data-theme-option=dark]').click()")
    await ev("document.querySelector('#map-settings').close()")
    assert await ev("document.documentElement.dataset.theme === 'dark' && localStorage.getItem('rails.theme') === 'dark'")

    # 6. Dark theme persists seamlessly across full page reload (zero light fallback).
    await ev("location.reload()")
    await wait("document.body?.dataset.mapReady === 'true'")
    after_reload = await ev("""({
        theme: document.documentElement.dataset.theme,
        bg: map.getPaintProperty('background', 'background-color'),
        ocean: map.getPaintProperty('ocean', 'fill-color'),
    })""")
    assert after_reload == {'theme': 'dark', 'bg': '#0d131a', 'ocean': '#08111d'}, after_reload
    await ev("localStorage.removeItem('rails.theme')")
    print("Desktop Dark Theme toggle, basemap round-trip, dynamic layers, settings, and reload persistence passed.")


async def check_mobile(ev, wait):
    await ev("document.querySelector('#theme-toggle').click()")
    rects = await ev("""(() => {
        const r = sel => {
            const b = document.querySelector(sel).getBoundingClientRect();
            return {left: b.left, right: b.right, top: b.top, bottom: b.bottom};
        };
        const btns = [...document.querySelectorAll('.basemap-switcher button')].map(b => b.getBoundingClientRect());
        return {
            tools: r('.map-panel-tools'),
            basemap: r('.basemap-control'),
            toggle: r('#theme-toggle'),
            count: btns.length,
            singleRow: btns.every(b => Math.abs(b.top - btns[0].top) <= 2),
        };
    })()""")
    assert rects['count'] == 4 and rects['singleRow'], rects
    assert rects['tools']['right'] < rects['basemap']['left'], rects
    assert rects['toggle']['right'] <= rects['tools']['right'] + 1, rects
    await ev("localStorage.removeItem('rails.theme')")
    print("Mobile (390x844) Dark Theme toolbar & 4-way basemap non-overlap verified OK.")


async def main():
    port = sys.argv[1]
    await drive(port, check_desktop)
    await drive(port, check_mobile, viewport=(390, 844))


if __name__ == '__main__':
    asyncio.run(main())
