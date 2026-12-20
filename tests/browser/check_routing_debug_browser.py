"""Verify subtle track-source labels in normal mode and ?debug=routing inspection overlays."""
import asyncio
import sys

from browser_driver import drive


async def check_normal(ev, wait):
    # Normal mode: routing debug pill and debug layers must stay inactive/hidden.
    base = await ev("""(() => ({
        pillHidden: document.querySelector('#routing-debug-pill')?.hidden === true,
        hasTripDebug: Boolean(map.getLayer('trip-debug-osm') || map.getLayer('trip-debug-fallback')),
        hasRegionDebug: Boolean(map.getLayer('region-debug-fallback')),
    }))()""")
    assert base == {'pillHidden': True, 'hasTripDebug': False, 'hasRegionDebug': False}, base

    # Open G1211 mid-journey and verify subtle track-source label in the panel note.
    await ev("""(() => {
        const t = Date.parse('2026-12-20T09:10:00+08:00');
        liveTimeline.jump(t);
        showTrip('26000G121100', '2026-12-20', false, false);
    })()""")
    await wait("document.querySelector('#panel .journey-note') && !document.querySelector('#panel .journey-note').hidden")
    note = await ev("document.querySelector('#panel .journey-note')?.textContent || ''")
    assert ('OSM双线' in note) or ('OSM单线' in note) or ('回退' in note), note
    assert await ev("!document.querySelector('#panel .routing-debug-summary')"), 'Unexpected debug summary in normal mode'


async def check_debug(ev, wait):
    # Debug mode (?debug=routing): banner visible, debug layers installed, viewport fallback scan active.
    dbg = await ev("""(() => ({
        pillVisible: document.querySelector('#routing-debug-pill')?.hidden === false,
        pillText: document.querySelector('#routing-debug-pill')?.textContent || '',
        hasTripDebugOsm: Boolean(map.getLayer('trip-debug-osm')),
        hasTripDebugFallback: Boolean(map.getLayer('trip-debug-fallback')),
    }))()""")
    assert dbg['pillVisible'], dbg
    assert 'OSM双线' in dbg['pillText'] and '回退' in dbg['pillText'], dbg
    assert dbg['hasTripDebugOsm'] and dbg['hasTripDebugFallback'], dbg

    # Trigger regional live traffic and verify region-debug-fallback layer + viewport telemetry.
    await ev("""(() => {
        const t = Date.parse('2026-12-28T10:30:00+08:00');
        map.jumpTo({center: toMapCoordinates([115.05, 37.90]), zoom: 8.5});
        liveTimeline.jump(t);
        regionLive.tick(t, true);
    })()""")
    await wait("spaceTime.stats?.complete && Boolean(map.getLayer('region-debug-fallback'))")
    vp = await ev("""(() => ({
        hasRegionFallbackLayer: Boolean(map.getLayer('region-debug-fallback')),
        pillText: document.querySelector('#routing-debug-pill')?.textContent || '',
        trains: regionLive.activeTrains().length,
    }))()""")
    assert vp['hasRegionFallbackLayer'] and vp['trains'] > 0, vp
    assert '视野实况：共' in vp['pillText'] and '回退' in vp['pillText'], vp

    # Select G1211 in debug mode: verify color-coded debug route features, panel summary, and URL preservation.
    await ev("showTrip('26000G121100', '2026-12-20', false, false)")
    await wait("Boolean(document.querySelector('#panel .routing-debug-summary'))")
    trip_dbg = await ev("""(() => {
        const feats = map.getSource('selected-route')?._data?.features || [];
        const debugLines = feats.filter(f => f.geometry.type === 'LineString' && f.properties.debugState);
        return {
            urlHasDebug: new URLSearchParams(location.search).get('debug') === 'routing',
            summary: document.querySelector('#panel .routing-debug-summary')?.textContent || '',
            debugLineCount: debugLines.length,
            states: [...new Set(debugLines.map(f => f.properties.debugState))],
        };
    })()""")
    assert trip_dbg['urlHasDebug'], trip_dbg
    assert '路由诊断：OSM' in trip_dbg['summary'] and '回退' in trip_dbg['summary'], trip_dbg
    assert trip_dbg['debugLineCount'] > 0 and 'double' in trip_dbg['states'], trip_dbg


async def main():
    base = sys.argv[1]
    if '/' not in base:
        base += '/'
    await drive(base, check_normal)
    sep = '&' if '?' in base else '?'
    await drive(f'{base}{sep}debug=routing', check_debug)
    print('routing-debug browser check OK')


if __name__ == '__main__':
    asyncio.run(main())
