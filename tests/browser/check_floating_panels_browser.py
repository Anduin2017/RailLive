"""Exercise search, map dismissal and the station board on a phone viewport."""
import asyncio
import sys

from browser_driver import drive


async def check(ev, wait):
    await ev("""window.q=s=>document.querySelector(s);
      window.visible=s=>!!q(s)?.getClientRects().length;
      window.blank=()=>{
        const canvas=map.getCanvas(), rect=canvas.getBoundingClientRect();
        const layers=map.getStyle().layers.filter(l=>l['source-layer']==='rail'||l.source==='rail-detail'||
          l.source==='selected-station'||l.source==='selected-route'||l.source==='region-trains'||
          l.source==='selected-train'||l.id.startsWith('station-pax')).map(l=>l.id);
        for(let y=100;y<rect.height-110;y+=12)for(let x=27;x<rect.width-65;x+=12){
          if(map.queryRenderedFeatures([x,y],{layers}).length)continue;
          const clientX=rect.left+x,clientY=rect.top+y;
          if(document.elementFromPoint(clientX,clientY)!==canvas)continue;
          for(const type of ['mousedown','mouseup','click'])canvas.dispatchEvent(new MouseEvent(type,{
            clientX,clientY,button:0,buttons:type==='mousedown'?1:0,bubbles:true,view:window}));
          return true;
        }
        return false;
      }""")
    assert await ev("visible('#query') && q('#search-toggle').getAttribute('aria-expanded')==='true'")
    assert await ev("blank() && sidebar.hidden && !visible('#query')")
    await ev("q('#search-toggle').click(); query.value='苏州北'; form.requestSubmit()")
    await wait("sidebar.dataset.window==='search' && panel.querySelector('.result')?.textContent.includes('苏州北')")
    await ev("panel.querySelector('.result').click()")
    await wait("sidebar.dataset.window==='info' && q('.station-tabs') && !visible('#query')")
    assert await ev("!q('.station-panel-switch') && q('.station-tabs').children.length===4 && !visible('#station-board')")
    assert await ev("visible('#sheet-minimize') && !sidebar.querySelector('#snapshot, .legend')")
    await ev("q('[data-station-tab=timetable]').click()")
    await wait("visible('#station-board .board-row') && visible('#panel')")
    assert await ev("q('#sidebar').getBoundingClientRect().bottom < q('.catalog-dock').getBoundingClientRect().top && q('#station-board .board-row').getBoundingClientRect().top < q('#sidebar').getBoundingClientRect().bottom && q('#panel').scrollWidth <= q('#panel').clientWidth + 2")
    await ev("q('#sheet-minimize').click()")
    assert await ev("sidebar.hidden && !visible('#station-board') && document.activeElement===sidebarToggle")
    await ev("q('#sidebar-toggle').click()")
    assert await ev("visible('#station-board') && !visible('#query')")
    await wait("!map.isMoving()")
    assert await ev("blank() && sidebar.hidden && !q('#station-board')")
    await ev("q('#search-toggle').click(); query.value='G1211'; form.requestSubmit()")
    await wait("sidebar.dataset.window==='info' && q('#panel h2')?.textContent==='G1211'")
    assert await ev("!visible('#query')")
    await ev("q('#sheet-handle').click()")
    await wait("sidebar.dataset.expanded==='true'")
    # 1. Android Chrome address-bar resize mid-drag must NOT abort pull-down and weld sheet to full!
    await ev("""(() => {
      const h = q('#sheet-handle');
      h.dispatchEvent(new PointerEvent('pointerdown', {pointerId: 11, isPrimary: true, button: 0, clientY: 16, bubbles: true}));
      window.dispatchEvent(new PointerEvent('pointermove', {pointerId: 11, isPrimary: true, button: 0, clientY: 120, bubbles: true}));
      window.dispatchEvent(new Event('resize'));
      window.dispatchEvent(new PointerEvent('pointerup', {pointerId: 11, isPrimary: true, button: 0, clientY: 140, bubbles: true}));
    })()""")
    await wait("sidebar.dataset.expanded==='false'")
    # 2. Real finger tap (pointerdown + pointerup, <6px slop) on #sheet-handle toggles half -> full -> half!
    await ev("""(() => {
      const h = q('#sheet-handle');
      h.dispatchEvent(new PointerEvent('pointerdown', {pointerId: 12, isPrimary: true, button: 0, clientY: 420, bubbles: true}));
      window.dispatchEvent(new PointerEvent('pointerup', {pointerId: 12, isPrimary: true, button: 0, clientY: 421, bubbles: true}));
    })()""")
    await wait("sidebar.dataset.expanded==='true'")
    # 3. Android Chrome pointercancel mid-pull collapses cleanly to half instead of snapping back to full!
    await ev("""(() => {
      const h = q('#sheet-handle');
      h.dispatchEvent(new PointerEvent('pointerdown', {pointerId: 13, isPrimary: true, button: 0, clientY: 16, bubbles: true}));
      window.dispatchEvent(new PointerEvent('pointermove', {pointerId: 13, isPrimary: true, button: 0, clientY: 110, bubbles: true}));
      window.dispatchEvent(new PointerEvent('pointercancel', {pointerId: 13, isPrimary: true, button: 0, clientY: 110, bubbles: true}));
    })()""")
    await wait("sidebar.dataset.expanded==='false'")
    # 4. Dragging down from title heading (.panel-heading non-button text) also collapses full -> half!
    await ev("q('#sheet-handle').click()")
    await wait("sidebar.dataset.expanded==='true'")
    await ev("""(() => {
      const title = q('#panel .panel-heading h2');
      title.dispatchEvent(new PointerEvent('pointerdown', {pointerId: 14, isPrimary: true, button: 0, clientY: 56, bubbles: true}));
      window.dispatchEvent(new PointerEvent('pointermove', {pointerId: 14, isPrimary: true, button: 0, clientY: 170, bubbles: true}));
      window.dispatchEvent(new PointerEvent('pointerup', {pointerId: 14, isPrimary: true, button: 0, clientY: 185, bubbles: true}));
    })()""")
    await wait("sidebar.dataset.expanded==='false'")
    await ev("q('#sheet-handle').click()")
    await wait("sidebar.dataset.expanded==='true'")
    await ev("q('#sheet-minimize').click()")
    assert await ev("sidebar.hidden && sidebar.dataset.expanded==='false'")
    await ev("q('#sidebar-toggle').click()")
    assert await ev("visible('#sheet-minimize') && q('#panel h2')?.textContent==='G1211'")
    await ev("q('#search-toggle').click()")
    assert await ev("visible('#query') && !q('#panel h2') && route.features.length===0")
    await ev("q('#about-toggle').click()")
    assert await ev("""sidebar.hidden && visible('#about-panel #snapshot') &&
      q('#snapshot').textContent.includes('座车站') && q('#about-panel .legend').children.length===5""")
    print('Phone panels, station board, train selection, minimize, map dismissal and About passed.')


if __name__ == '__main__':
    asyncio.run(drive(sys.argv[1], check, viewport=(390, 844)))
