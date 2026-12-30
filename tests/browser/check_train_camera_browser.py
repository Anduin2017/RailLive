"""Exercise heading-up train navigation on a phone-sized map and the real timeline."""
import asyncio
import sys

from browser_driver import drive


async def check(ev, wait):
    await ev("""window.q=s=>document.querySelector(s);
        window.cam=()=>q('.journey-cameras button:nth-child(2)');
        window.flat=()=>q('.journey-cameras button');
        window.seek=s=>liveTimeline.jump(liveTimeline.midnight('2026-12-29')+1000*s);
        window.pressed=b=>b.getAttribute('aria-pressed')==='true';
        window.head=()=>map.getSource('selected-train')?._data.features[0];
        window.tracking=()=>head() && pressed(cam()) && Math.abs(map.getPitch()-60)<0.01 &&
          Math.abs(map.project(head().geometry.coordinates).x-map.getCanvas().clientWidth*.5)<1 &&
          Math.abs(map.project(head().geometry.coordinates).y-map.getCanvas().clientHeight*.65)<1 &&
          Math.abs((map.getBearing()-head().properties.bearing+540)%360-180)<0.5;
        window.selectG1501=()=>{q('#query').value='G1501';q('#search').requestSubmit()};
        seek(10*3600+25*60);""")
    assert await ev("!cam() && map.getMaxPitch()===60 && q('.basemap-switcher').children.length===4")
    await ev("followView.autoFollow=true;selectG1501()")
    await wait("flat() && pressed(flat()) && !cam().hidden")
    assert await ev("map.getPitch()===0 && !pressed(cam()) && Math.abs(map.project(head().geometry.coordinates).y-map.getCanvas().clientHeight/3)<1")
    await ev("cam().click()")
    await wait("tracking() && sidebar.hidden && aboutPanel.hidden")
    assert await ev("pressed(q('#fast-basemap')) && !pressed(flat()) && map.getZoom()===13")
    # Across the Zhengzhou East stop G1501 turns from Jingguang HSR onto Zhengfu HSR.
    angles=[]
    for sec in (10*3600+25*60,10*3600+34*60,10*3600+50*60,10*3600+25*60):
        await ev(f'seek({sec})')
        await wait('tracking()')
        angles.append(await ev('map.getBearing()'))
    assert abs((angles[2]-angles[0]+180)%360-180)>25, angles
    assert abs(angles[0]-angles[3])<0.1, angles
    await ev("seek(10*3600+37*60)")
    parked=await ev('[map.getBearing(),...map.getCenter().toArray()]')
    await ev("seek(10*3600+37*60+20)")
    assert await ev('[map.getBearing(),...map.getCenter().toArray()]')==parked

    await ev("""seek(10*3600+50*60);q('#live-speed').value='32';
        q('#live-speed').dispatchEvent(new Event('change'));q('[data-rate="-1"]').click()""")
    await wait("liveTimeline.playbackRate===-32 && tracking()")
    # Both the zoom control and manual zoom-out must work during playback.
    for target in (14,15):
        await ev("q('.mapboxgl-ctrl-zoom-in').click()")
        await wait(f"Math.abs(map.getZoom()-{target})<0.001 && !map.isZooming() && tracking()")
    assert await ev("map.getMaxZoom()>=17")
    await ev("q('.mapboxgl-ctrl-zoom-out').click()")
    await wait("Math.abs(map.getZoom()-14)<0.001 && !map.isZooming() && tracking()")
    await ev("q('#live-minimize').click()")
    start=await ev('map.getCenter().toArray()')
    await asyncio.sleep(.4)
    await wait('tracking()')
    assert await ev('map.getCenter().toArray()')!=start
    assert await ev("q('#live-clock').hidden && liveTimeline.playbackRate===-32")
    await ev("q('#live-toggle').click()")
    await ev("q('[data-rate=\"0\"]').click();q('#fast-basemap').click()")
    assert await ev("pressed(q('#fast-basemap')) && tracking()")
    await ev("q('.mapboxgl-ctrl-zoom-in').click()")
    await wait("map.getZoom()===15 && !map.isZooming() && tracking()")
    await ev("sidebarToggle.click();flat().click()")
    assert await ev("!sidebar.hidden")
    assert await ev("pressed(flat()) && !pressed(cam()) && map.getPitch()===0")
    await ev("cam().click()")
    await wait("map.getZoom()===15 && tracking()")
    await ev("seek(15*3600+58*60)")
    await wait("cam().hidden && !pressed(cam()) && map.getPitch()===0")
    await ev("seek(10*3600+50*60);cam().click();clearMapSelection()")
    assert await ev("!cam() && map.getPitch()===0 && pressed(q('#fast-basemap'))")
    # This run (T6991 on Jibin HSR) has no primary shape. Its dwell between two
    # reconstructed OSM legs must keep a camera target until the train leaves.
    await ev("""followView.autoFollow=false;seek(14*3600+54*60);q('#query').value='T6991';q('#search').requestSubmit()""")
    await wait("cam() && !cam().hidden && !pressed(flat()) && !pressed(cam()) && q('#panel h2').textContent==='T6991'")
    await ev('cam().click();seek(14*3600+56*60)')
    await wait("tracking() && head().properties.parked")
    await ev('seek(14*3600+57*60+30)')
    await wait('tracking() && !head().properties.parked')
    await ev("q('#satellite-basemap').click()")
    assert await ev("tracking()")
    await ev("q('#fast-basemap').click()")
    print('Phone follow, turn at Zhengzhou East, dwell, reverse and exit passed. Bearings:',angles)


if __name__=='__main__':
    asyncio.run(drive(sys.argv[1],check,(390,844)))
