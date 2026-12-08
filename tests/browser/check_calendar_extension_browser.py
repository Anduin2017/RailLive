"""Verify cross-day/LIVE run re-selection and 28-day periodic horizon extension."""
import asyncio
import sys
from browser_driver import drive


async def check(ev, wait):
    await ev("""window.q=s=>document.querySelector(s);
      window.jump=(day,sec)=>liveTimeline.jump(liveTimeline.midnight(day)+sec*1000);
      window.lookup=n=>{q('#query').value=n;q('#search').requestSubmit()};
      window.place=(lon,lat,z)=>map.jumpTo({center:toMapCoordinates([lon,lat]),zoom:z});
      window.feats=()=>map.getSource('region-trains')?._data?.features.filter(x=>!x.properties.car)||[];
      window.f=n=>feats().find(x=>x.properties.number===n);
      if(q('#live-clock').hidden)q('#live-toggle').click();""")

    await wait("spaceTime.horizon()?.horizonDate==='2027-01-31'")
    assert await ev("spaceTime.horizon().windowStartDate==='2027-01-04' && spaceTime.horizon().cycleDays===28")

    # 1. C6295 off-day (2026-12-09 01:59:38): no stale '已终到', honest off-day banner.
    await ev("jump('2026-12-09', 1*3600+59*60+38); lookup('C6295')")
    await wait("q('#panel h2')?.textContent==='C6295' && q('.live-runs') && !q('.live-runs').hidden")
    assert await ev("""q('.journey-hero').hidden &&
      q('.live-runs').innerText.includes('2026-12-09 · 快照无覆盖此日的班次') &&
      q('.live-runs').innerText.includes('跳到 2026-11-23 始发')""")

    # Jump to 2026-11-23 start -> active on 11-23 -> jump back to 2026-12-09 -> clears old run!
    await ev("[...q('.live-runs').querySelectorAll('button')].find(b=>b.textContent.includes('2026-11-23')).click()")
    await wait("!q('.journey-hero').hidden && q('#live-date').value==='2026-11-23'")
    assert await ev("q('.live-runs').hidden && !q('.journey-header').innerText.includes('已终到')")

    await ev("jump('2026-12-09', 1*3600+59*60+38)")
    await wait("q('.journey-hero').hidden && !q('.live-runs').hidden")
    assert await ev("q('.live-runs').innerText.includes('2026-12-09 · 快照无覆盖此日的班次')")

    # Jump to 2026-11-23 again, then click red LIVE button -> must unpin/clear 11-23 run!
    await ev("[...q('.live-runs').querySelectorAll('button')].find(b=>b.textContent.includes('2026-11-23')).click()")
    await wait("!q('.journey-hero').hidden && q('#live-date').value==='2026-11-23'")
    await ev("q('#live-now').click()")
    await wait("q('#live-now').getAttribute('aria-pressed')==='true' && q('.journey-hero').hidden && !q('.live-runs').hidden")
    assert await ev("q('.live-runs').innerText.includes('快照无覆盖此日的班次')")

    # Explicit dated deep-link on an off-day must keep .live-runs visible with date & switcher, and LIVE unpins it.
    await ev("jump('2026-12-09', 1*3600+59*60+38); void showTrip('76000C629500', '2026-11-23')")
    await wait("q('#panel h2')?.textContent==='C6295' && !q('.journey-hero').hidden")
    assert await ev("""!q('.live-runs').hidden &&
      q('.live-runs').innerText.includes('所选班次') &&
      q('.live-runs').innerText.includes('2026-11-23') &&
      q('.live-runs').innerText.includes('切换班次')""")
    await ev("q('#live-now').click()")
    await wait("q('.journey-hero').hidden && !q('.live-runs').hidden")

    # 2. Daily train G1211 crossing midnight 23:59:55 -> 00:00:05 automatically switches to new day's run.
    await ev("jump('2026-11-19', 23*3600+59*60+55); lookup('G1211')")
    await wait("q('#panel h2')?.textContent==='G1211' && !q('.journey-hero').hidden")
    assert await ev("q('.journey-header').innerText.includes('已终到') && q('.live-runs').hidden")
    await ev("jump('2026-11-20', 5)")
    await wait("q('.journey-header').innerText.includes('等待始发')")
    assert await ev("q('.live-runs').hidden && q('.journey-stops li').innerText.includes('待始发')")

    # 3. Post-horizon 28-day periodic extension on boundary 2027-02-01 and far-future 2028-05-01.
    for future_day in ('2027-02-01', '2028-05-01'):
        await ev(f"clearMapSelection(); jump('{future_day}', 47110); void place(120.64, 31.42, 10)")
        await wait(f"spaceTime.stats.complete && f('G1211')?.properties.day==='{future_day}'")
        assert await ev("q('#region-status').textContent.includes('按快照末期图定周期推演')")

    # Click G1211 on the regional map on 2028-05-01 -> selects 2028-05-01 run cleanly with cycle note.
    await ev("window.headPt=map.project(f('G1211').geometry.coordinates)")
    await wait("map.queryRenderedFeatures(headPt,{layers:['region-heading']}).some(x=>x.properties.number==='G1211' && x.properties.day==='2028-05-01')")
    await ev("void map.fire('click',{originalEvent:{target:map.getCanvas()},point:headPt,lngLat:map.unproject(headPt)})")
    await wait("q('#panel h2')?.textContent==='G1211' && map.getSource('selected-train')?._data.features.length===5")
    assert await ev("""!q('.journey-hero').hidden &&
      q('.journey-header').innerText.includes('运行中') &&
      q('.live-runs').hidden &&
      [...q('.journey').querySelectorAll('.meta')].some(n=>!n.hidden && n.textContent.includes('按末期 28 天图定周期推演'))""")

    # Active multi-day overnight train Z164 (550000Z16408) across horizon seam (2027-02-01) and far future (2027-03-15).
    for z_day in ('2027-02-01', '2027-03-15'):
        await ev(f"jump('{z_day}', 19*3600+22*60); void showTrip('550000Z16408')")
        await wait("q('#panel h2')?.textContent.startsWith('Z164') && q('.live-runs') && !q('.live-runs').hidden")
        text = await ev("q('.live-runs').innerText")
        assert text.count('在途') == 2 and '前两日' in text, (z_day, text)
        assert await ev("[...q('.journey').querySelectorAll('.meta')].some(n=>!n.hidden && n.textContent.includes('按末期 28 天图定周期推演'))")

    # Retired pre-2026-11-25 Z164 (550000Z16407), retired K157, and early-ended C6295 must NOT be resurrected beyond horizon.
    await ev("jump('2027-03-15', 19*3600+22*60); void showTrip('550000Z16407')")
    await wait("q('#panel h2')?.textContent.startsWith('Z164') && q('.journey-hero')?.hidden && !q('.live-runs').hidden")
    assert await ev("q('.live-runs').innerText.includes('2027-03-15 · 快照无覆盖此日的班次')")

    await ev("jump('2027-03-15', 2*3600); lookup('C6295')")
    await wait("q('#panel h2')?.textContent==='C6295' && !q('.live-runs').hidden")
    assert await ev("""q('.journey-hero').hidden &&
      q('.live-runs').innerText.includes('2027-03-15 · 快照无覆盖此日的班次') &&
      q('.live-runs').innerText.includes('跳到 2026-11-23 始发')""")

    await ev("jump('2027-03-15', 12*3600); lookup('K157')")
    await wait("q('#panel h2')?.textContent.includes('K157') && !q('.live-runs').hidden")
    assert await ev("q('.journey-hero').hidden && q('.live-runs').innerText.includes('2027-03-15 · 快照无覆盖此日的班次')")

    # Station departure/arrival board across 2027-01-31 23:55 seam and on 2028-05-01.
    await ev("jump('2027-01-31', 23*3600+55*60); void showStation('AOH')")
    await wait("document.querySelectorAll('.board-departures button').length===10 && document.querySelectorAll('.board-arrivals button').length===10")
    assert await ev("q('#station-board .station-live > .meta').hidden")

    await ev("jump('2028-05-01', 11*3600+33*60+29)")
    await wait("q('#station-board .board-clock time')?.textContent.startsWith('2028-05-01')")
    assert await ev("""document.querySelectorAll('.board-departures button').length===10 &&
      document.querySelectorAll('.board-arrivals button').length===10 &&
      !q('#station-board .station-live > .meta').hidden &&
      q('#station-board .station-live > .meta').textContent.includes('按末期 28 天图定周期推演')""")

    # Station symbols on 2028-05-01 keep active hub platform tiers instead of degrading to unknown.
    await ev("void showStation('e648d816e810494b9e7e08aa11b2ad7a')")
    await wait("map.queryRenderedFeatures({layers:['selected-station-ring']}).some(x=>x.properties.kid==='e648d816e810494b9e7e08aa11b2ad7a')")
    assert await ev("""JSON.stringify(map.getLayoutProperty('selected-station-ring','icon-image'))
      .includes('e648d816e810494b9e7e08aa11b2ad7a')""")

    print('Passed Bug 1 cross-day/LIVE re-selection and 28-day post-horizon periodic schedule extension.')


if __name__ == '__main__':
    asyncio.run(drive(sys.argv[1], check))
