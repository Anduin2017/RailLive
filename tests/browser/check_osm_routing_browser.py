"""Verify Phase-2 nationwide OSM railway corridor routing in both dynamic and static modes."""
import asyncio
import sys

from browser_driver import drive


async def check(ev, wait):
    # 1. Verify motionPath(points, trackSpans) preserves exact reparameterized length, distances, and per-span flags.
    unit = await ev("""(() => {
        const pts = [[118.0, 32.0], [118.05, 32.0], [118.10, 32.0], [118.15, 32.0]];
        const spans = [
            [0, 1, 0, 5000, 3],      // double-track OSM (directedTrack + osmRouted)
            [1, 2, 5000, 10000, 2],  // single-track OSM (osmRouted only)
            [2, 3, 10000, 15000, 0], // GTFS fallback
        ];
        const path = motionPath(pts, spans);
        return {
            length: path.length,
            d0: path.distances[0],
            d1: path.distances[1],
            d3: path.distances[3],
            fDouble: path.flagsAt(2500),
            fSingle: path.flagsAt(7500),
            fFallback: path.flagsAt(12500),
            leftDouble: usesSyntheticLeftOffset(path.flagsAt(2500)),
            leftSingle: usesSyntheticLeftOffset(path.flagsAt(7500)),
            leftFallback: usesSyntheticLeftOffset(path.flagsAt(12500)),
        };
    })()""")
    assert unit['length'] == 15000 and unit['d1'] == 5000 and unit['d3'] == 15000, unit
    assert unit['fDouble'] == {'directedTrack': True, 'osmRouted': True}, unit
    assert unit['fSingle'] == {'directedTrack': False, 'osmRouted': True}, unit
    assert unit['fFallback'] == {'directedTrack': False, 'osmRouted': False}, unit
    assert unit['leftDouble'] is False and unit['leftSingle'] is False and unit['leftFallback'] is True, unit

    # 2. Verify live Nanjing South trains carry OSM directedTrack flags (no double 2.5m synthetic offset).
    await ev("""(() => {
        const t = Date.parse('2026-12-28T14:27:00+08:00');
        map.jumpTo({center: toMapCoordinates([118.7932, 31.9708]), zoom: 14.5});
        liveTimeline.jump(t);
        regionLive.tick(t, true);
    })()""")
    await wait("spaceTime.stats?.complete && map.getSource('region-trains')?._data?.features?.length > 10")
    nj = await ev("""(() => {
        const t = Date.parse('2026-12-28T14:27:00+08:00');
        const b = map.getBounds();
        const pts = [b.getWest(), b.getEast()].flatMap(x => [b.getSouth(), b.getNorth()].map(y => fromMapCoordinates(x, y)));
        const box = [Math.min(...pts.map(p => p[0])), Math.min(...pts.map(p => p[1])),
                     Math.max(...pts.map(p => p[0])), Math.max(...pts.map(p => p[1]))];
        const w = spaceTime.windowAt(t, box, 1, null);
        const runs = w?.runs || [];
        const osmCount = runs.filter(r => r.osmRouted).length;
        const dirCount = runs.filter(r => r.directedTrack).length;
        return {total: runs.length, osmCount, dirCount};
    })()""")
    assert nj['total'] >= 10, nj
    assert nj['osmCount'] / nj['total'] >= 0.85, nj
    assert nj['dirCount'] / nj['total'] >= 0.80, nj

    # 3. Verify selected trip (/api/trip/<id>) for G1501 & G1211 returns OSM trackSpans and aligns with region-trains.
    trips_check = await ev("""(async () => {
        const out = {};
        for (const num of ['G1501', 'G1211']) {
            const search = await get('/api/search?q=' + num);
            const match = search.trains.find(t => t.number === num || (t.numbers || []).includes(num));
            const trip = await get('/api/trip/' + match.id);
            trip.matchedPath = matchTrainPath(trip);
            out[num] = {
                id: trip.id,
                osmRouted: Boolean(trip.osmRouted),
                directedTrack: Boolean(trip.directedTrack),
                spans: trip.trackSpans?.length || 0,
                pts: trip.geometry?.length || 0,
                matchedLen: trip.matchedPath?.path?.length || 0,
            };
        }
        return out;
    })()""")
    for num in ('G1501', 'G1211'):
        info = trips_check[num]
        assert info['osmRouted'] and info['directedTrack'] and info['spans'] >= 1 and info['matchedLen'] > 100000, (num, info)

    # 4. Cross-region hub spot checks: Beijing South, Chongqing North, Guangzhou South.
    hubs = [
        ('北京南', [116.3789, 39.8650]),
        ('重庆北', [106.5494, 29.6097]),
        ('广州南', [113.2690, 22.9888]),
    ]
    hub_stats = {}
    for name, center in hubs:
        await ev(f"""(() => {{
            const t = Date.parse('2026-12-28T14:27:00+08:00');
            map.jumpTo({{center: toMapCoordinates({center}), zoom: 13.5}});
            liveTimeline.jump(t);
            regionLive.tick(t, true);
        }})()""")
        await wait("spaceTime.stats?.complete")
        st = await ev("""(() => {
            const t = Date.parse('2026-12-28T14:27:00+08:00');
            const b = map.getBounds();
            const pts = [b.getWest(), b.getEast()].flatMap(x => [b.getSouth(), b.getNorth()].map(y => fromMapCoordinates(x, y)));
            const box = [Math.min(...pts.map(p => p[0])), Math.min(...pts.map(p => p[1])),
                         Math.max(...pts.map(p => p[0])), Math.max(...pts.map(p => p[1]))];
            const w = spaceTime.windowAt(t, box, 1, null);
            const runs = w?.runs || [];
            return {total: runs.length, osm: runs.filter(r => r.osmRouted).length, dir: runs.filter(r => r.directedTrack).length};
        })()""")
        assert st['total'] >= 1 and st['osm'] / st['total'] >= 0.70, (name, st)
        hub_stats[name] = st

    print('Phase-2 nationwide OSM routing browser check OK:', nj, trips_check, hub_stats, flush=True)


if __name__ == '__main__':
    asyncio.run(drive(sys.argv[1], check))
