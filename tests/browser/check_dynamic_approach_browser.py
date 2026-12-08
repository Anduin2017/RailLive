"""Verify dynamic two-stage station approach deceleration by train class and station scale."""
import asyncio
import sys

from browser_driver import drive


async def check(ev, wait):
    # 1. Verify approachProfile differentiates train class (G/C vs D vs conventional) and station scale.
    profiles = await ev("""(()=>{
        const smallG = approachProfile('G1251', 0.22, false);
        const hubG   = approachProfile('G1211', 0.9414, true);
        const hubD   = approachProfile('D3307', 0.90, false);
        const hubZ   = approachProfile('Z518',  0.8482, true);
        const tight  = motionLeg(0, 120000, 26 * 60, [{start:0, end:120000, ratio:1, line:{name:'京沪高速线', speed:350}}], true, hubG);
        return {
            smallGKmh: smallG.speed * 3.6, smallGLen: smallG.length,
            hubGKmh: hubG.speed * 3.6,     hubGLen: hubG.length,
            hubDKmh: hubD.speed * 3.6,     hubDLen: hubD.length,
            hubZKmh: hubZ.speed * 3.6,     hubZLen: hubZ.length,
            tightFeasible: Boolean(tight), tightPeak: tight?.peakKmh ?? 0,
        };
    })()""")
    assert 78 < profiles['smallGKmh'] <= 80 and 900 < profiles['smallGLen'] < 1100, profiles
    assert 65 <= profiles['hubGKmh'] < 68 and 3400 < profiles['hubGLen'] < 3700, profiles
    assert 61 < profiles['hubDKmh'] < 64 and 2600 < profiles['hubDLen'] < 2900, profiles
    assert 37 < profiles['hubZKmh'] < 39 and 2000 < profiles['hubZLen'] < 2300, profiles
    assert profiles['tightFeasible'] and 310 < profiles['tightPeak'] <= 350.1, profiles

    # 2. Verify G1211 real trajectory: intermediate stop (苏州北) vs mega-hub terminal (上海虹桥),
    # and confirm catalog trip_metrics match live playback across G, D, Z, and multi-number K trains.
    motion = await ev("""(async()=>{
        const trip = await get('/api/trip/26000G121100');
        trip.matchedPath = matchTrainPath(trip);
        const model = makeTrainMotion(trip);
        const stops = trip.matchedPath.stops;
        const suzhou = stops.find(s => s.name === '苏州北');
        const hongqiao = stops.find(s => s.name === '上海虹桥');
        const s3 = model.state(suzhou.arrival - 180);
        const s2 = model.state(suzhou.arrival - 120);
        const h3 = model.state(hongqiao.arrival - 180);
        const h2 = model.state(hongqiao.arrival - 120);
        const h1 = model.state(hongqiao.arrival - 60);
        return {
            suzhouScale: trip.stops.find(s => s.name === '苏州北').scale,
            hongqiaoScale: trip.stops.find(s => s.name === '上海虹桥').scale,
            suzhouRem3m: suzhou.at - s3.at, suzhouSpeed3m: s3.speed,
            suzhouRem2m: suzhou.at - s2.at, suzhouSpeed2m: s2.speed,
            hongqiaoRem3m: hongqiao.at - h3.at, hongqiaoSpeed3m: h3.speed,
            hongqiaoRem2m: hongqiao.at - h2.at, hongqiaoSpeed2m: h2.speed,
            hongqiaoRem1m: hongqiao.at - h1.at, hongqiaoSpeed1m: h1.speed,
        };
    })()""")
    assert motion['suzhouScale'] < 0.40 and motion['hongqiaoScale'] > 0.90, motion
    assert motion['suzhouRem3m'] > 5500 and motion['suzhouSpeed3m'] > 200, motion
    assert 2500 < motion['hongqiaoRem3m'] < 3300 and 64 < motion['hongqiaoSpeed3m'] < 75, motion
    assert 1500 < motion['hongqiaoRem2m'] < 2100 and 64 < motion['hongqiaoSpeed2m'] < 70, motion
    assert 600 < motion['hongqiaoRem1m'] < 1050 and 60 < motion['hongqiaoSpeed1m'] < 70, motion
    print('G1211 approach profile verified:',
          f"苏州北@T-3m={motion['suzhouRem3m']/1000:.2f}km ({motion['suzhouSpeed3m']:.1f}km/h),",
          f"上海虹桥@T-3m={motion['hongqiaoRem3m']/1000:.2f}km ({motion['hongqiaoSpeed3m']:.1f}km/h),",
          f"T-2m={motion['hongqiaoRem2m']/1000:.2f}km ({motion['hongqiaoSpeed2m']:.1f}km/h)", flush=True)

    for number in ('G1211', 'D2638', 'Z164', 'K1456'):
        parity = await ev(f"""(async()=>{{
            const row = (await get('/api/catalog/trains?q={number}')).rows.find(
                r => r.name.split('/').includes('{number}'));
            const [trip, display] = await Promise.all([
                get('/api/trip/' + row.id), get('/api/region-live?trip=' + row.id)]);
            trip.matchedPath = matchTrainPath(trip);
            const model = makeTrainMotion(trip);
            let km = 0, peak = 0;
            for (let i = 0; i < trip.stops.length - 1; i++) {{
                const fallback = display.find(l => l.seq === i);
                if (fallback) {{
                    km += fallback.path.at(-1)[0] / 1000;
                    peak = Math.max(peak, displayMotion(fallback, (fallback.start + fallback.end) / 2).speed);
                }} else {{
                    const start = timetableSeconds(trip.stops[i].departure);
                    const end = timetableSeconds(trip.stops[i + 1].arrival);
                    const leg = model.state((start + end) / 2).leg;
                    km += leg.distance / 1000;
                    for (let t = 0; t < end - start; t++) peak = Math.max(peak, leg.sample(t).speed);
                }}
            }}
            const elapsed = timetableSeconds(trip.stops.at(-1).arrival) - timetableSeconds(trip.stops[0].departure);
            return [Math.abs(km - row.distanceKm), Math.abs(km * 3600 / elapsed - row.averageKmh), row.peakKmh - peak];
        }})()""")
        assert max(map(abs, parity[:2])) < 0.001 and -0.001 <= parity[2] < 1, (number, parity)

    # 3. Verify selected-train rendering and space-time regional tiles agree during Hongqiao throat crawl.
    await ev("""(async()=>{
        window.epoch = liveTimeline.midnight('2026-11-19');
        window.seekSec = s => liveTimeline.jump(window.epoch + s * 1000);
        seekSec(48600);
        await showTrip('26000G121100', '2026-11-19', 'region');
    })()""")
    samples = {}
    for sec in (48600, 48660, 48720):  # 13:30 (T-3m), 13:31 (T-2m), 13:32 (T-1m) into 13:33 Hongqiao arrival
        await ev(f'seekSec({sec})')
        await wait("map.getSource('selected-train')?._data.features[0]")
        samples[sec] = await ev("map.getSource('selected-train')._data.features[0].geometry.coordinates")

    await ev("""clearMapSelection();
        window.regionalG1211 = () => map.getSource('region-trains')?._data?.features.find(
            f => !f.properties.car && f.properties.number === 'G1211');""")
    for sec, coords in samples.items():
        await ev(f"seekSec({sec}); void map.jumpTo({{center:{coords}, zoom:12}})")
        await wait("spaceTime.stats.complete && regionalG1211()")
        rx, ry = await ev("regionalG1211().geometry.coordinates")
        gap_m = (((rx - coords[0]) * 95000) ** 2 + ((ry - coords[1]) * 111000) ** 2) ** 0.5
        assert gap_m < 120, (sec, gap_m, coords, [rx, ry])
    print('Catalog metrics and space-time regional tiles match live playback (<120m) across all classes.', flush=True)


if __name__ == '__main__':
    asyncio.run(drive(sys.argv[1], check, (1400, 850)))
