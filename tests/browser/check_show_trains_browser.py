"""Verify the map setting switch that hides and restores all trains on the map."""
import asyncio
import sys

from browser_driver import drive


async def hide_and_check(ev, wait):
    await ev("""localStorage.removeItem('rails.showTrains');
        liveTimeline.jump(liveTimeline.midnight('2026-11-25')+13*3600000);
        void map.jumpTo({center:toMapCoordinates([120.62,31.32]),zoom:10});""")
    await wait("document.querySelector('#map-show-trains')?.checked===true")
    await wait("map.getLayer('region-heading') && map.queryRenderedFeatures({layers:['region-heading']}).length")
    await wait("document.querySelectorAll('.dwell-marker').length>0")

    # Select a running train so both regional and selected train layers are active.
    await ev("""const hit=map.queryRenderedFeatures({layers:['region-heading']})[0];
        showTrip(hit.properties.id,hit.properties.day,'region');""")
    await wait("map.getSource('selected-train')?._data.features.length && map.queryRenderedFeatures({layers:['selected-train-heading']}).length")
    assert await ev("!document.querySelector('.journey-cameras button').hidden")

    # Open settings and turn off "显示列车".
    await ev("""document.querySelector('#open-map-settings').click();
        const toggle=document.querySelector('#map-show-trains');
        toggle.click();""")
    await wait("!map.getSource('region-trains') && !map.getLayer('region-heading') && !map.getSource('selected-train') && !map.getLayer('selected-train-heading')")
    assert await ev("document.querySelectorAll('.dwell-marker').length===0")
    assert await ev("document.querySelector('#region-status').textContent==='已隐藏列车'")
    assert await ev("document.querySelector('.journey-cameras button').hidden")
    assert await ev("route.features.length>0 && Boolean(map.getLayer('trip-line'))")
    assert await ev("localStorage.getItem('rails.showTrains')==='false'")

    # Panning, seeking, or toggling train-label options must keep trains hidden.
    await ev("""document.querySelector('[data-train-label=\"destination\"]').click();
        document.querySelector('#map-settings').close();
        liveTimeline.jump(liveTimeline.midnight('2026-11-25')+13*3600000+60000);
        void map.jumpTo({center:toMapCoordinates([120.65,31.33]),zoom:10});""")
    await asyncio.sleep(0.4)
    assert await ev("!map.getSource('region-trains') && !map.getSource('selected-train') && document.querySelectorAll('.dwell-marker').length===0")


async def persist_and_restore(ev, wait):
    try:
        # Reload must preserve the hidden preference and never render trains.
        assert await ev("document.querySelector('#map-show-trains').checked===false")
        await ev("""liveTimeline.jump(liveTimeline.midnight('2026-11-25')+13*3600000);
            void map.jumpTo({center:toMapCoordinates([120.62,31.32]),zoom:10});""")
        await wait("""(() => {
            const layers = ['osm_rail_hsr_low','osm_rail_r_low','osm_rail_rr_low','osm_rail_hsr_surface','osm_rail_r_surface','osm_rail_rr_surface']
              .filter(id => map.getLayer(id));
            return layers.length && map.queryRenderedFeatures({layers}).length;
        })()""")
        await asyncio.sleep(0.4)
        assert await ev("!map.getSource('region-trains') && !map.getLayer('region-heading') && document.querySelectorAll('.dwell-marker').length===0")
        assert await ev("document.querySelector('#region-status').textContent==='已隐藏列车'")

        # Selecting a train while hidden shows its route and timetable without drawing train icons.
        await ev("search('G1211');")
        await wait("panel.querySelector('h2')?.textContent.includes('G1211') && route.features.length>0")
        await asyncio.sleep(0.3)
        assert await ev("!map.getSource('selected-train') && !map.getLayer('selected-train-heading')")
        assert await ev("document.querySelector('.journey-cameras button').hidden")

        # Turning "显示列车" back on restores selected train, regional traffic, dwell badges, and layer order.
        await ev("""document.querySelector('#open-map-settings').click();
            document.querySelector('#map-show-trains').click();
            document.querySelector('#map-settings').close();""")
        await wait("map.getLayer('region-heading') && map.queryRenderedFeatures({layers:['region-heading']}).length")
        await wait("map.getSource('selected-train')?._data.features.length")
        assert await ev("localStorage.getItem('rails.showTrains')==='true'")
        assert await ev("!document.querySelector('.journey-cameras button').hidden")
        assert await ev("""(()=>{
            const ids=map.getStyle().layers.map(l=>l.id);
            return ids.indexOf('region-label') < ids.indexOf('selected-train-caption');
        })()""")
        print("Show-trains switch hid regional/selected trains and dwell badges, persisted across reload, and restored cleanly.")
    finally:
        await ev("localStorage.removeItem('rails.showTrains'); localStorage.removeItem('rails.trainLabels.destination');")


async def main(port):
    await drive(port, hide_and_check)
    await drive(port, persist_and_restore)


if __name__ == '__main__':
    asyncio.run(main(sys.argv[1]))
