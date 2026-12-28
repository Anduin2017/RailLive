"""Verify 30h cyclic dual-thumb overnight timeline scrubber, trip chapter band,
magnetic stop keyframe snapping, and prev/next stop stepping on desktop & mobile."""
import asyncio
import sys

from browser_driver import drive


async def check_desktop(ev, wait):
    await ev("if (document.querySelector('#live-clock').hidden) document.querySelector('#live-toggle').click()")
    await wait("!document.querySelector('#live-clock').hidden")

    # Helper to drag a visible handle by dxPx using real PointerEvents.
    await ev("""window.__dragThumb = (selector, dxPx, opts = {}) => {
      const thumb = document.querySelector(selector);
      const rect = thumb.getBoundingClientRect();
      const x0 = rect.left + rect.width / 2;
      const y0 = rect.top + rect.height / 2;
      thumb.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, button: 0, pointerId: 11, clientX: x0, clientY: y0, shiftKey: Boolean(opts.shiftKey)}));
      window.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, cancelable: true, button: 0, pointerId: 11, clientX: x0 + dxPx, clientY: y0, shiftKey: Boolean(opts.shiftKey)}));
      const midState = {
        date: document.querySelector('#live-date').value,
        time: document.querySelector('#live-time').value,
        bubbleHidden: document.querySelector('.live-scrub-bubble').hidden,
        bubbleText: document.querySelector('.live-scrub-bubble').textContent,
        dayChanged: document.querySelector('.live-scrub-bubble').dataset.dayChanged,
        snapped: document.querySelector('.live-scrub-bubble').dataset.snapped,
        snappedDots: document.querySelectorAll('.live-stop-dot.is-snapped').length,
        handles: liveTimeline.scrubberHandles,
      };
      if (!opts.keepHeld) {
        window.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, cancelable: true, button: 0, pointerId: 11, clientX: x0 + dxPx, clientY: y0}));
      }
      return midState;
    };""")

    # 1. Midday (12:00) with no train selected: only 1 handle visible, trip bar & chapter band hidden.
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + 12 * 3600 * 1000)")
    midday = await ev("""(() => ({
      aHidden: document.querySelector('[data-thumb="0"]').hidden,
      bHidden: document.querySelector('[data-thumb="1"]').hidden,
      tripBarHidden: document.querySelector('#live-trip-bar').hidden,
      bandHidden: document.querySelector('.live-trip-band').hidden,
      dotCount: document.querySelectorAll('.live-stop-dot').length,
      handles: liveTimeline.scrubberHandles,
    }))()""")
    assert not midday['aHidden'] and midday['bHidden'] and len(midday['handles']) == 1, midday
    assert midday['tripBarHidden'] and midday['bandHidden'] and midday['dotCount'] == 0, midday

    # 2. Safe daytime track click at 70% (= 18:00) jumps cleanly to 18:00 on 2026-12-28.
    await ev("""(() => {
      const rail = document.querySelector('.live-scrubber-rail');
      const r = rail.getBoundingClientRect();
      rail.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, button: 0, clientX: r.left + r.width * 0.70, clientY: r.top + r.height / 2}));
    })()""")
    assert await ev("document.querySelector('#live-date').value === '2026-12-28' && document.querySelector('#live-time').value.startsWith('18:00')")

    # 3. Clicking inside the +/-3h wings (5% or 95%) must be ignored (no accidental date jump!).
    await ev("""(() => {
      const rail = document.querySelector('.live-scrubber-rail');
      const r = rail.getBoundingClientRect();
      rail.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, button: 0, clientX: r.left + r.width * 0.05, clientY: r.top + r.height / 2}));
      rail.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, button: 0, clientX: r.left + r.width * 0.95, clientY: r.top + r.height / 2}));
    })()""")
    assert await ev("document.querySelector('#live-date').value === '2026-12-28' && document.querySelector('#live-time').value.startsWith('18:00')")

    # 4. Jump to 2026-12-28 23:30 -> TWO handles appear (primary at right, relay twin in left wing).
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (23 * 3600 + 30 * 60) * 1000)")
    late = await ev("""(() => ({
      aHidden: document.querySelector('[data-thumb="0"]').hidden,
      bHidden: document.querySelector('[data-thumb="1"]').hidden,
      aRole: document.querySelector('[data-thumb="0"]').dataset.role,
      bRole: document.querySelector('[data-thumb="1"]').dataset.role,
      bWing: document.querySelector('[data-thumb="1"]').dataset.wing,
      railW: document.querySelector('.live-scrubber-rail').getBoundingClientRect().width,
    }))()""")
    assert not late['aHidden'] and not late['bHidden'], late
    assert late['aRole'] == 'primary' and late['bRole'] == 'relay' and late['bWing'] == 'left', late

    # 5. Drag right primary handle forward +1.5h across midnight -> becomes 2026-12-29 01:00!
    dx_fwd = (1.5 / 30.0) * late['railW']
    crossed = await ev(f"window.__dragThumb('[data-thumb=\"0\"]', {dx_fwd})")
    assert crossed['date'] == '2026-12-29' and crossed['time'].startswith('01:00'), crossed
    assert not crossed['bubbleHidden'] and crossed['dayChanged'] == 'true', crossed
    after_rel = await ev("""(() => ({
      bubbleHidden: document.querySelector('.live-scrub-bubble').hidden,
      date: document.querySelector('#live-date').value,
      time: document.querySelector('#live-time').value,
      bWing: document.querySelector('[data-thumb="1"]').dataset.wing,
      bHidden: document.querySelector('[data-thumb="1"]').hidden,
    }))()""")
    assert after_rel['bubbleHidden'] and after_rel['date'] == '2026-12-29' and after_rel['bWing'] == 'right' and not after_rel['bHidden'], after_rel

    # 6. Drag right-wing relay handle BACK left -2h across midnight -> returns to 2026-12-28 23:00!
    dx_back = (-2.0 / 30.0) * late['railW']
    backed = await ev(f"window.__dragThumb('[data-thumb=\"1\"]', {dx_back})")
    assert backed['date'] == '2026-12-28' and backed['time'].startswith('23:00'), backed

    # 7. Grab LEFT-wing relay handle at 23:00 and drag right +5h -> crosses midnight to 2026-12-29 04:00!
    dx_relay = (5.0 / 30.0) * late['railW']
    relayed = await ev(f"window.__dragThumb('[data-thumb=\"1\"]', {dx_relay})")
    assert relayed['date'] == '2026-12-29' and relayed['time'].startswith('04:00'), relayed
    assert await ev("document.querySelector('[data-thumb=\"1\"]').hidden === true")

    # 8. Select G1 (Beijing South -> Shanghai Hongqiao) running on 2026-12-28 and verify chapter band, stop dots, magnetic snap & step nav!
    g1_date = await ev("""(async () => {
      const hits = await get('/api/search?q=G1');
      const cands = hits.trains.filter(t => t.number === 'G1' && t.origin === '北京南');
      for (const c of cands) {
        const trip = await get('/api/trip/' + encodeURIComponent(c.id));
        if (trip.dates?.includes('20261228')) {
          liveTimeline.jump(liveTimeline.midnight('2026-12-28') + 9 * 3600 * 1000);
          await showTrip(c.id, '2026-12-28');
          return '2026-12-28';
        }
      }
      const fallback = cands[0] || hits.trains[0];
      const trip = await get('/api/trip/' + encodeURIComponent(fallback.id));
      const d = trip.dates.at(-1);
      const isoDate = d.slice(0, 4) + '-' + d.slice(4, 6) + '-' + d.slice(6);
      liveTimeline.jump(liveTimeline.midnight(isoDate) + 9 * 3600 * 1000);
      await showTrip(fallback.id, isoDate);
      return isoDate;
    })()""")
    assert g1_date, g1_date
    await wait("!document.querySelector('#live-trip-bar').hidden && document.querySelectorAll('.live-stop-dot').length >= 3")

    g1_info = await ev("""(() => {
      const ov = liveTimeline.scrubberOverlay;
      const railW = document.querySelector('.live-scrubber-rail').getBoundingClientRect().width;
      const band = document.querySelector('.live-trip-band');
      const midStop = ov.keyframes[Math.min(2, ov.keyframes.length - 1)];
      return {
        summary: document.querySelector('.live-trip-summary').textContent,
        bandHidden: band.hidden,
        dotCount: document.querySelectorAll('.live-stop-dot').length,
        kfCount: ov.keyframes.length,
        railW,
        midStop,
        handles: liveTimeline.scrubberHandles,
      };
    })()""")
    assert not g1_info['bandHidden'] and g1_info['dotCount'] == g1_info['kfCount'] and g1_info['kfCount'] >= 3, g1_info
    assert 'G1' in g1_info['summary'], g1_info

    # Drag thumb near intermediate stop (offset by ~3px before the dot) -> MUST magnetically snap & show station bubble!
    target_u = g1_info['midStop']['u']
    cur_u = g1_info['handles'][0]['u']
    dx_near_stop = (target_u - cur_u) * g1_info['railW'] - 3.0
    snapped = await ev(f"window.__dragThumb('[data-thumb=\"0\"]', {dx_near_stop})")
    assert snapped['snapped'] == 'true' and snapped['snappedDots'] == 1, snapped
    assert g1_info['midStop']['name'] in snapped['bubbleText'], snapped
    assert not snapped['bubbleHidden'], snapped

    # Click '下一站 ›' and '‹ 上一站' buttons to flip between stops cleanly!
    before_step = await ev("liveTimeline.time()")
    await ev("document.querySelector('#live-stop-next').click()")
    after_next = await ev("liveTimeline.time()")
    assert after_next > before_step, (before_step, after_next)
    await ev("document.querySelector('#live-stop-prev').click()")
    after_prev = await ev("liveTimeline.time()")
    assert after_prev < after_next, (after_next, after_prev)

    # 9. Select overnight multi-day train Z21 (Beijing West -> Lhasa) and verify wing spanning + cross-midnight stepping!
    z21_date = await ev("""(async () => {
      const hits = await get('/api/search?q=Z21');
      const cands = hits.trains.filter(t => t.number === 'Z21');
      for (const c of cands) {
        const trip = await get('/api/trip/' + encodeURIComponent(c.id));
        if (trip.dates?.includes('20261228')) {
          liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (21 * 3600 + 30 * 60) * 1000);
          await showTrip(c.id, '2026-12-28');
          return '2026-12-28';
        }
      }
      const fallback = cands[0] || hits.trains[0];
      const trip = await get('/api/trip/' + encodeURIComponent(fallback.id));
      const d = trip.dates.at(-1);
      const isoDate = d.slice(0, 4) + '-' + d.slice(4, 6) + '-' + d.slice(6);
      liveTimeline.jump(liveTimeline.midnight(isoDate) + (21 * 3600 + 30 * 60) * 1000);
      await showTrip(fallback.id, isoDate);
      return isoDate;
    })()""")
    await wait("document.querySelector('.live-trip-summary').textContent.includes('Z21')")

    z21_info = await ev("""(() => {
      const ov = liveTimeline.scrubberOverlay;
      const band = document.querySelector('.live-trip-band');
      return {
        summary: document.querySelector('.live-trip-summary').textContent,
        continuesRight: band.dataset.continuesRight,
        bandWidthPct: parseFloat(band.style.width),
        keyframes: ov.keyframes.map(k => ({name: k.name, wing: k.wing, u: k.u})),
      };
    })()""")
    assert z21_info['continuesRight'] == 'true' and z21_info['bandWidthPct'] > 10, z21_info

    # Step forward across midnight using '下一站 ›' — selected Z21 run must remain active across midnight!
    crossed_mid = False
    for _ in range(8):
        disabled = await ev("document.querySelector('#live-stop-next').disabled")
        if disabled:
            break
        await ev("document.querySelector('#live-stop-next').click()")
        cur_date = await ev("document.querySelector('#live-date').value")
        if cur_date > z21_date:
            crossed_mid = True
            break
    assert crossed_mid, "Expected Z21 '下一站 ›' stepping to cross midnight cleanly"
    assert await ev("!document.querySelector('#live-trip-bar').hidden && document.querySelector('.live-trip-summary').textContent.includes('Z21')")

    # 10. Deselect train -> trip bar, chapter band & stop dots disappear cleanly!
    await ev("liveTimeline.clearTripSelection()")
    cleared = await ev("""(() => ({
      tripBarHidden: document.querySelector('#live-trip-bar').hidden,
      bandHidden: document.querySelector('.live-trip-band').hidden,
      dotCount: document.querySelectorAll('.live-stop-dot').length,
    }))()""")
    assert cleared['tripBarHidden'] and cleared['bandHidden'] and cleared['dotCount'] == 0, cleared

    print('Desktop 30h scrubber + chapter band + magnetic stop keyframes + overnight stepping passed.')


async def check_mobile(ev, wait):
    await ev("if (document.querySelector('#live-clock').hidden) document.querySelector('#live-toggle').click()")
    await wait("!document.querySelector('#live-clock').hidden")
    await ev("""(async () => {
      const hits = await get('/api/search?q=Z21');
      const cands = hits.trains.filter(t => t.number === 'Z21');
      for (const c of cands) {
        const trip = await get('/api/trip/' + encodeURIComponent(c.id));
        if (trip.dates?.includes('20261228')) {
          liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (23 * 3600 + 30 * 60) * 1000);
          await showTrip(c.id, '2026-12-28');
          return;
        }
      }
      const fallback = cands[0] || hits.trains[0];
      const trip = await get('/api/trip/' + encodeURIComponent(fallback.id));
      const d = trip.dates.at(-1);
      const isoDate = d.slice(0, 4) + '-' + d.slice(4, 6) + '-' + d.slice(6);
      liveTimeline.jump(liveTimeline.midnight(isoDate) + (23 * 3600 + 30 * 60) * 1000);
      await showTrip(fallback.id, isoDate);
    })()""")
    await wait("!document.querySelector('#live-trip-bar').hidden && document.querySelector('.live-trip-summary').textContent.includes('Z21')")

    mob = await ev("""(() => {
      const clock = document.querySelector('#live-clock').getBoundingClientRect();
      const rail = document.querySelector('.live-scrubber-rail').getBoundingClientRect();
      const bar = document.querySelector('#live-trip-bar').getBoundingClientRect();
      const prevBtn = document.querySelector('#live-stop-prev').getBoundingClientRect();
      const nextBtn = document.querySelector('#live-stop-next').getBoundingClientRect();
      const playBtn = document.querySelector('[data-rate="1"]').getBoundingClientRect();
      const liveNow = document.querySelector('#live-now').getBoundingClientRect();
      const dateBox = document.querySelector('#live-date').getBoundingClientRect();
      const minBtn = document.querySelector('#live-minimize').getBoundingClientRect();
      const ticks = [...document.querySelectorAll('.live-ticks span')].map(s => {
        const r = s.getBoundingClientRect();
        return {text: s.textContent, left: r.left, right: r.right};
      });
      let overlap = false;
      for (let i = 1; i < ticks.length; i++) {
        if (ticks[i].left < ticks[i - 1].right - 1) overlap = true;
      }
      return {
        overflowX: document.documentElement.scrollWidth > window.innerWidth,
        clockRight: clock.right,
        clockHeight: Math.round(clock.height),
        winW: window.innerWidth,
        railW: rail.width,
        barHeight: bar.height,
        prevRight: prevBtn.right,
        nextRight: nextBtn.right,
        singleRowHeader: Math.abs(dateBox.top - minBtn.top) <= 6,
        singleRowPlayback: Math.abs(playBtn.top - liveNow.top) <= 6,
        overlap,
        ticks,
      };
    })()""")
    assert not mob['overflowX'] and not mob['overlap'] and mob['railW'] >= 280, mob
    assert mob['singleRowHeader'] and mob['singleRowPlayback'] and mob['clockHeight'] <= 190, mob
    assert mob['barHeight'] <= 36 and mob['nextRight'] <= mob['clockRight'] + 1, mob
    print('Mobile (390x844) 30h scrubber + trip bar + overnight band layout passed.')


async def main():
    port = sys.argv[1]
    await drive(port, check_desktop, viewport=(1440, 900))
    await drive(port, check_mobile, viewport=(390, 844))


if __name__ == '__main__':
    asyncio.run(main())
