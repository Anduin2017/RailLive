"""Verify interactive single-line Time-Distance Running Diagram on desktop and mobile viewports."""
import asyncio
import sys

from browser_driver import drive


async def check_desktop(ev, wait):
    # 1. Open 京沪高速线 on 2026-12-28 14:25 and click '#open-line-diagram'.
    await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (14 * 3600 + 25 * 60) * 1000)")
    await ev("showLine('京沪高速线')")
    await wait("!!document.querySelector('#open-line-diagram')")
    btn_ok = await ev("""(() => {
      const b = document.querySelector('#open-line-diagram');
      const r = b.getBoundingClientRect();
      return b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
    })()""")
    assert btn_ok, 'Open diagram button not hittable'

    await ev("document.querySelector('#open-line-diagram').click()")
    await wait("lineDiagram.isOpen && !!lineDiagram.data && document.querySelector('.diagram-loading')?.hidden")
    info = await ev("""(() => {
      const d = lineDiagram.data;
      const c = document.querySelector('.diagram-canvas');
      const r = c.getBoundingClientRect();
      const ctx = c.getContext('2d');
      const img = ctx.getImageData(0, 0, c.width, c.height).data;
      let nonWhite = 0;
      for (let i = 0; i < img.length; i += 64) {
        if (img[i] < 240 || img[i+1] < 240 || img[i+2] < 240) nonWhite++;
      }
      return {
        stations: d.stations.length,
        totalKm: d.totalKm,
        total: d.stats.total,
        down: d.stats.down,
        up: d.stats.up,
        view: lineDiagram.view,
        canvasW: r.width,
        canvasH: r.height,
        nonWhite,
      };
    })()""")
    assert info['stations'] >= 20 and info['totalKm'] >= 1300, info
    assert info['total'] >= 400 and info['down'] >= 180 and info['up'] >= 180, info
    assert info['view']['classFilter'] == 'fast' and info['view']['dirFilter'] == 'down' and info['nonWhite'] > 500, info

    # Verify OSM physical-track exclusions remove Shiji HSR D1603 & Huning Intercity leaks on 京沪高速线 (2026-12-27).
    await ev("""(() => {
      const inp = document.querySelector('#diagram-date');
      inp.value = '2026-12-27';
      inp.dispatchEvent(new Event('change', {bubbles: true}));
    })()""")
    await wait("lineDiagram.view.dateStr === '2026-12-27' && !!lineDiagram.data")
    dec27 = await ev("""(() => {
      const ids = new Set(lineDiagram.data.trains.map(t => t.id));
      const nums = new Set(lineDiagram.data.trains.map(t => t.number));
      return {hasD1603: ids.has('26000D16030P') || nums.has('D1603'), hasD3060: ids.has('55000D306003'), total: lineDiagram.data.stats.total};
    })()""")
    assert not dec27['hasD1603'] and not dec27['hasD3060'] and dec27['total'] >= 400, dec27
    await ev("""(() => {
      const inp = document.querySelector('#diagram-date');
      inp.value = '2026-12-28';
      inp.dispatchEvent(new Event('change', {bubbles: true}));
    })()""")
    await wait("lineDiagram.view.dateStr === '2026-12-28' && !!lineDiagram.data")

    # 2. Direction filter (default 'down' -> switch 'up' -> 'both' -> back to 'down'), zoom preset, and search.
    await ev("document.querySelector('[data-diag-dir=up]').click()")
    assert await ev("lineDiagram.view.dirFilter === 'up'")
    await ev("document.querySelector('[data-diag-dir=both]').click()")
    assert await ev("lineDiagram.view.dirFilter === 'both'")
    await ev("document.querySelector('[data-diag-dir=down]').click()")
    await ev("document.querySelector('[data-diag-preset=afternoon]').click()")
    assert await ev("lineDiagram.view.viewStart === 43200 && lineDiagram.view.viewEnd === 64800")

    await ev("""(() => {
      const inp = document.querySelector('.diagram-search');
      inp.value = 'G1';
      inp.dispatchEvent(new Event('input', {bubbles: true}));
    })()""")
    stats_text = await ev("document.querySelector('.diagram-stats').textContent")
    assert '显示 ' in stats_text, stats_text
    await ev("""(() => {
      const inp = document.querySelector('.diagram-search');
      inp.value = '';
      inp.dispatchEvent(new Event('input', {bubbles: true}));
    })()""")

    # 3. Click a real train slash segment on the canvas -> pins inspector -> click '在地图上跟踪'.
    clicked_train = await ev("""(() => {
      const d = lineDiagram.data;
      const tr = d.trains.find(t => t.isFast && t.segments.some(s => !s.dwell && s.t0 >= 44000 && s.t1 <= 63000));
      const seg = tr.segments.find(s => !s.dwell && s.t0 >= 44000 && s.t1 <= 63000);
      const midT = (seg.t0 + seg.t1) / 2;
      const midKm = (seg.km0 + seg.km1) / 2;
      const c = document.querySelector('.diagram-canvas');
      const r = c.getBoundingClientRect();
      const left = r.width < 560 ? 76 : 112;
      const right = 14, top = 30, bottom = 14, padY = 12;
      const px = left + ((midT - 43200) / (64800 - 43200)) * (r.width - left - right);
      const py = top + padY + (midKm / d.totalKm) * (r.height - top - bottom - padY * 2);
      const cx = r.left + px, cy = r.top + py;
      for (const type of ['pointerdown', 'pointerup']) {
        c.dispatchEvent(new PointerEvent(type, {clientX: cx, clientY: cy, button: 0, pointerId: 1, bubbles: true}));
      }
      return tr.displayNumber;
    })()""")
    await wait("!!document.querySelector('.diagram-primary-btn')")
    insp_check = await ev("""(() => {
      const dlg = document.querySelector('#line-diagram-dialog').getBoundingClientRect();
      const closeBtn = document.querySelector('#line-diagram-dialog .catalog-close').getBoundingClientRect();
      const trackBtn = document.querySelector('.diagram-primary-btn').getBoundingClientRect();
      return {
        text: document.querySelector('.diagram-inspector').textContent,
        closeInside: closeBtn.right <= dlg.right + 1,
        trackInside: trackBtn.right <= dlg.right + 1,
      };
    })()""")
    assert '在地图上跟踪' in insp_check['text'] and '跳至该时刻' in insp_check['text'], (clicked_train, insp_check)
    assert insp_check['closeInside'] and insp_check['trackInside'], insp_check

    await ev("document.querySelector('.diagram-primary-btn').click()")
    await wait("!lineDiagram.isOpen && !!document.querySelector('#panel h2')")
    assert await ev("liveTimeline.playing === true")
    await ev("liveTimeline.jump(liveTimeline.time())")

    # 4. Cold-start ?line=沪宁城际线&diagram=1&date=2026-12-28 deep link + Dark Theme.
    await ev("location.assign('./?line=' + encodeURIComponent('沪宁城际线') + '&diagram=1&date=2026-12-28')")
    await wait("document.body?.dataset.mapReady === 'true'")
    await wait("lineDiagram.isOpen && !!lineDiagram.data && document.querySelector('.diagram-loading')?.hidden")
    deep = await ev("""(() => {
      const d = lineDiagram.data;
      return {
        date: lineDiagram.view.dateStr,
        cls: lineDiagram.view.classFilter,
        fast: d.stats.fast,
        total: d.stats.total,
      };
    })()""")
    assert deep['date'] == '2026-12-28' and deep['cls'] == 'fast' and deep['fast'] >= 200, deep

    # Toggle Dark Theme while diagram is open and verify dark toolbar styling.
    await ev("document.documentElement.dataset.theme = 'dark'")
    dark_bg = await ev("getComputedStyle(document.querySelector('.diagram-toolbar')).backgroundColor")
    assert dark_bg == 'rgb(20, 30, 40)', dark_bg
    await ev("document.documentElement.dataset.theme = 'light'")

    # Closing removes ?diagram=1 from URL.
    await ev("document.querySelector('#line-diagram-dialog .catalog-close').click()")
    await wait("!lineDiagram.isOpen && !new URLSearchParams(location.search).has('diagram')")
    print('Desktop Line Running Diagram (京沪高速线 + 沪宁城际线 deep link + dark theme) passed.')


async def check_mobile(ev, wait):
    await ev("location.assign('./?line=' + encodeURIComponent('沪宁城际线') + '&diagram=1&date=2026-12-28')")
    await wait("document.body?.dataset.mapReady === 'true'")
    await wait("lineDiagram.isOpen && !!lineDiagram.data && document.querySelector('.diagram-loading')?.hidden")
    mob = await ev("""(() => {
      const vw = window.innerWidth, vh = window.innerHeight;
      const dlg = document.querySelector('#line-diagram-dialog').getBoundingClientRect();
      const closeBtn = document.querySelector('#line-diagram-dialog .catalog-close');
      const cr = closeBtn.getBoundingClientRect();
      const chip = document.querySelector('.diagram-chip');
      const chr = chip.getBoundingClientRect();
      const c = document.querySelector('.diagram-canvas').getBoundingClientRect();
      return {
        overflow: document.documentElement.scrollWidth > vw,
        dlgInBounds: dlg.left >= 0 && dlg.right <= vw + 1 && dlg.top >= 0 && dlg.bottom <= vh + 1,
        closeHittable: closeBtn.contains(document.elementFromPoint(cr.left + cr.width / 2, cr.top + cr.height / 2)),
        chipHittable: chip.contains(document.elementFromPoint(chr.left + chr.width / 2, chr.top + chr.height / 2)),
        canvasW: c.width,
        canvasH: c.height,
      };
    })()""")
    assert not mob['overflow'] and mob['dlgInBounds'], mob
    assert mob['closeHittable'] and mob['chipHittable'], mob
    assert mob['canvasW'] >= 340 and mob['canvasH'] >= 300, mob
    await ev("document.querySelector('#line-diagram-dialog .catalog-close').click()")
    await wait("!lineDiagram.isOpen")
    print('Mobile (390x844) Line Running Diagram layout & hit-testing passed.')


async def main():
    port = sys.argv[1]
    await drive(port, check_desktop, viewport=(1440, 900))
    await drive(port, check_mobile, viewport=(390, 844))


if __name__ == '__main__':
    asyncio.run(main())
