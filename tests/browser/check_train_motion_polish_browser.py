"""Verify Phase-1 train motion polish: hub platformExit guard, smooth 2.5m left-hand offset with Phase-2 switch, station fade, and per-car curved high-zoom consist."""
import asyncio
import sys

from browser_driver import drive


async def check(ev, wait):
    # 1. Verify platformExit skips large multi-yard hubs (>28m offset) and smoothly blends small stations (<=28m).
    pe = await ev("""(() => {
        const base = s => [118.79 + s / 95000, 31.97];
        const hubStation = [118.79, 31.97 + 220 / 111200]; // 220m sideways (like Nanjing South)
        const smallStation = [118.79, 31.97 + 15 / 111200]; // 15m sideways
        const hubCurve = platformExit(base, 0, hubStation, 100);
        const smallCurve = platformExit(base, 0, smallStation, 20);
        return {
            hubSkipped: hubCurve === base,
            smallShiftedAtStart: Math.abs(smallCurve(0)[1] - smallStation[1]) < 1e-7,
            smallReturnedAtEnd: Math.abs(smallCurve(200)[1] - base(200)[1]) < 1e-7,
        };
    })()""")
    assert pe == {'hubSkipped': True, 'smallShiftedAtStart': True, 'smallReturnedAtEnd': True}, pe

    # 2. Verify 2.5m China Railway left-hand offset, ~5.0m opposite-direction separation, smooth corner transition,
    #    and automatic disable when Phase-2 directedTrack / osmRouted metadata is present.
    left = await ev("""(() => {
        const lat = 31.97, cosLat = Math.cos(lat * Math.PI / 180);
        const mPerLon = 111320 * cosLat, mPerLat = 111320;
        const east = s => [118.79 + s / mPerLon, lat];
        const west = s => [118.79 - s / mPerLon, lat];
        const eastL = leftTrackCurve(east, {})(100);
        const westL = leftTrackCurve(west, {})(100);
        // Eastbound shifts North (+lat), Westbound shifts South (-lat) => ~5.0m separation
        const eastShiftM = (eastL[1] - lat) * mPerLat;
        const westShiftM = (westL[1] - lat) * mPerLat;

        // Escape hatch for Phase-2 directed OSM tracks (zero double-offset)
        const directed = leftTrackCurve(east, {directedTrack: true});
        const osmRouted = leftTrackCurve(east, {osmRouted: true});

        // Smooth corner check: 90-degree bend at s=200 (East -> North)
        const bend = s => s <= 200
            ? [118.79 + s / mPerLon, lat]
            : [118.79 + 200 / mPerLon, lat + (s - 200) / mPerLat];
        const bendL = leftTrackCurve(bend, {});
        let maxLateralJumpM = 0;
        let prev = bendL(120);
        for (let s = 125; s <= 280; s += 5) {
            const cur = bendL(s);
            const stepM = Math.hypot((cur[0] - prev[0]) * mPerLon, (cur[1] - prev[1]) * mPerLat);
            // Expected step along track is ~5m; any jump above 6.2m would indicate corner snap.
            if (stepM > maxLateralJumpM) maxLateralJumpM = stepM;
            prev = cur;
        }
        return {
            eastShiftM,
            westShiftM,
            separationM: eastShiftM - westShiftM,
            directedUntouched: directed === east,
            osmRoutedUntouched: osmRouted === east,
            maxCornerStepM: maxLateralJumpM,
        };
    })()""")
    assert 2.3 <= left['eastShiftM'] <= 2.7, left
    assert -2.7 <= left['westShiftM'] <= -2.3, left
    assert 4.7 <= left['separationM'] <= 5.3, left
    assert left['directedUntouched'] and left['osmRoutedUntouched'], left
    assert left['maxCornerStepM'] < 5.6, left

    # 3. Verify smooth station fade-in / fade-out opacity curve.
    fade = await ev("""(() => ({
        atDep: stationFadeOpacity(100, 100, 500),
        midDep: stationFadeOpacity(106, 100, 500),
        cruise: stationFadeOpacity(200, 100, 500),
        midArr: stationFadeOpacity(494, 100, 500),
        nearArr: stationFadeOpacity(499.5, 100, 500),
    }))()""")
    assert 0.05 <= fade['atDep'] <= 0.12, fade
    assert 0.45 <= fade['midDep'] <= 0.62, fade
    assert fade['cruise'] == 1, fade
    assert 0.45 <= fade['midArr'] <= 0.62, fade
    assert 0.05 <= fade['nearArr'] <= 0.2, fade

    # 4. Verify high-zoom real physical train length (~210m) & per-car curved track adherence (no rigid-stick whip).
    consist = await ev("""(() => {
        const lat = 31.97, cosLat = Math.cos(lat * Math.PI / 180);
        const mPerLon = 111320 * cosLat, mPerLat = 111320;
        const R = 300; // 300m radius turnout curve
        const curved = s => {
            const theta = s / R;
            return [118.79 + (R * Math.sin(theta)) / mPerLon, lat + (R * (1 - Math.cos(theta))) / mPerLat];
        };
        const headAt = 240;
        const makeHead = () => ({
            type: 'Feature',
            geometry: {type: 'Point', coordinates: curved(headAt)},
            properties: {id: 'TEST', day: '2026-12-28', parked: false, prefix: 'G', bearing: trackBearingAt(curved, headAt, 20), opacity: 0.7}
        });
        map.jumpTo({center: curved(headAt), zoom: 12});
        const lowCars = trainCarriages(makeHead(), headAt, curved, -Infinity, 1);

        map.jumpTo({center: curved(headAt), zoom: 15.8});
        const highCars = trainCarriages(makeHead(), headAt, curved, -Infinity, 1);
        const headBearing = highCars[0].properties.bearing;
        const tailBearing = highCars.at(-1).properties.bearing;
        const bearingSpread = Math.abs(((headBearing - tailBearing) % 360 + 540) % 360 - 180);

        // Verify every single carriage lies on the circular curve (radius error < 1m) and inherits opacity.
        let maxRadialErrM = 0;
        for (const car of highCars) {
            const [x, y] = car.geometry.coordinates;
            const dx = (x - 118.79) * mPerLon;
            const dy = (y - lat) * mPerLat - R;
            const radialErr = Math.abs(Math.hypot(dx, dy) - R);
            if (radialErr > maxRadialErrM) maxRadialErrM = radialErr;
        }
        const allOpacityOk = highCars.every(c => Math.abs((c.properties.opacity ?? 1) - 0.7) < 1e-6);

        // Also check origin departure (at = 5m): must NOT collapse to 1 lonely square!
        const originPath = [[0, 118.79, lat], [1000, 118.80, lat]];
        const originCurve = leftTrackCurve(s => extendedTrackPoint(originPath, s), {});
        const originHead = {
            type: 'Feature',
            geometry: {type: 'Point', coordinates: originCurve(5)},
            properties: {id: 'ORG', day: '2026-12-28', parked: false, prefix: 'G', bearing: trackBearingAt(originCurve, 5, 20), opacity: 0.2}
        };
        const originCars = trainCarriages(originHead, 5, originCurve, -Infinity, 1);
        return {
            lowCount: lowCars.length,
            highCount: highCars.length,
            bearingSpread,
            maxRadialErrM,
            allOpacityOk,
            originCount: originCars.length
        };
    })()""")
    assert consist['lowCount'] == 5, consist
    assert consist['highCount'] >= 14, consist
    assert consist['bearingSpread'] > 25, consist  # curves independently along the 300m arc!
    assert consist['maxRadialErrM'] < 1.0, consist  # every car hugs the rail within 1m!
    assert consist['allOpacityOk'] is True, consist
    assert consist['originCount'] >= 14 and abs(consist['originCount'] - consist['highCount']) <= 1, consist  # zero toothpaste-worm chopping!

    # 5. Live Nanjing South integration: confirm icon-opacity paint expression & full multi-car moving trains with zero parked pileup.
    await ev("""(() => {
        const t = Date.parse('2026-12-28T14:27:00+08:00');
        map.jumpTo({center: toMapCoordinates([118.7932, 31.9708]), zoom: 15.2});
        liveTimeline.jump(t);
        regionLive.tick(t, true);
    })()""")
    await wait("spaceTime.stats?.complete && map.getSource('region-trains')?._data?.features?.length > 10")
    nj = await ev("""(() => {
        const feats = map.getSource('region-trains')._data.features;
        const moving = feats.filter(f => !f.properties.parked && !f.properties.count);
        const byTrain = new Map();
        for (const f of moving) {
            const k = f.properties.id + '/' + f.properties.day;
            byTrain.set(k, (byTrain.get(k) || 0) + 1);
        }
        const counts = [...byTrain.values()];
        const parked = feats.filter(f => f.properties.parked === true);
        const orphanParked = parked.filter(f => f.properties.parkedConsist !== true);
        const iconOpacity = map.getPaintProperty('region-heading', 'icon-opacity');
        return {
            trainCount: counts.length,
            minCars: Math.min(...counts),
            maxCars: Math.max(...counts),
            parkedCount: parked.length,
            orphanParkedCount: orphanParked.length,
            iconOpacity,
        };
    })()""")
    assert nj['trainCount'] >= 1 and nj['minCars'] >= 10, nj
    assert nj['orphanParkedCount'] == 0, nj  # high-zoom parked trains only render as structured consists on platform tracks
    assert nj['iconOpacity'] == ['coalesce', ['get', 'opacity'], 1], nj
    print("Phase-1 train motion polish verified OK:", consist, nj)


if __name__ == '__main__':
    asyncio.run(drive(sys.argv[1], check))
