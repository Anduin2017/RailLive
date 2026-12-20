"""Verify self-built OSM z=1..12 railway vector tiles, hub yards, western trunks and track click lookup."""
import asyncio
import sys

from browser_driver import drive


async def check(ev, wait):
    # Pause live train GeoJSON updates so map.loaded() stays deterministic during peak daytime hours.
    await ev("liveTimeline.jump(liveTimeline.time());")
    # 1. Confirm osm-rail source is active with maxzoom=12 and legacy rail layers are removed.
    meta = await ev("""(() => {
        const s = map.getStyle();
        const src = s.sources['osm-rail'];
        const hasLegacy = s.layers.some(l => l.source === 'openmaptiles' && l['source-layer'] === 'rail');
        return {type: src?.type, minzoom: src?.minzoom, maxzoom: src?.maxzoom, hasLegacy, maxMapZoom: map.getMaxZoom()};
    })()""")
    assert meta == {'type': 'vector', 'minzoom': 1, 'maxzoom': 12, 'hasLegacy': False, 'maxMapZoom': 17}, meta

    # 2. Western China z=4.5: Qinghai-Tibet & Lanxin trunks must render continuously at low zoom.
    await ev("void map.jumpTo({center:toMapCoordinates([94.0,35.5]),zoom:4.5});")
    await wait("map.loaded() && map.queryRenderedFeatures({layers:['osm_rail_r_low']}).length > 5")
    west_names = await ev("[...new Set(map.queryRenderedFeatures({layers:['osm_rail_r_low']}).map(f=>f.properties['name:zh']).filter(Boolean))]")
    assert '青藏线' in west_names and '兰新线' in west_names, west_names[:20]

    # 3. Suzhou SIP z=14.8: parallel HSR (沪宁城际线) & conventional (京沪线) both render and track click opens detail card.
    await ev("void map.jumpTo({center:toMapCoordinates([120.6622,31.3384]),zoom:14.8});")
    await wait("map.loaded() && map.queryRenderedFeatures({layers:['osm_rail_hsr_surface']}).length && map.queryRenderedFeatures({layers:['osm_rail_r_surface']}).length")
    suzhou_hsr = await ev("[...new Set(map.queryRenderedFeatures({layers:['osm_rail_hsr_surface']}).map(f=>f.properties['name:zh']))]")
    assert '沪宁城际线' in suzhou_hsr, suzhou_hsr
    clicked_sz = await ev("""(() => {
        const canvas = map.getCanvas(), rect = canvas.getBoundingClientRect();
        const b = document.querySelector('#sidebar-toggle');
        if (b?.getAttribute('aria-expanded') === 'true') b.click();
        for (let dy = -24; dy <= 24; dy += 2) {
            const x = rect.width * 0.5, y = rect.height * 0.5 + dy;
            const hits = map.queryRenderedFeatures([x, y], {layers: ['osm_rail_hsr_surface']});
            if (hits.some(f => f.properties['name:zh'] === '沪宁城际线')) {
                for (const type of ['mousedown','mouseup','click'])
                    canvas.dispatchEvent(new MouseEvent(type, {clientX: rect.left + x, clientY: rect.top + y, button: 0, bubbles: true, view: window}));
                return true;
            }
        }
        return false;
    })()""")
    assert clicked_sz, 'Failed to hit 沪宁城际线 at Suzhou SIP'
    await wait("panel.querySelector('.line-facts') && panel.innerText.includes('沪宁城际线')")

    # 4. Nanjing South z=15.3: platforms, yard sidings, and HSR mainlines all render; clicking HSR opens 京沪高速线.
    await ev("clearMapSelection(); void map.jumpTo({center:toMapCoordinates([118.7932,31.9708]),zoom:15.3});")
    await wait("map.loaded() && map.queryRenderedFeatures({layers:['osm_platform']}).length >= 10 && map.queryRenderedFeatures({layers:['osm_rail_yard']}).length >= 1")
    clicked_nj = await ev("""(() => {
        const canvas = map.getCanvas(), rect = canvas.getBoundingClientRect();
        for (let y = rect.height * 0.25; y < rect.height * 0.75; y += 6) {
            for (let x = rect.width * 0.25; x < rect.width * 0.75; x += 12) {
                const hits = map.queryRenderedFeatures([x, y], {layers: ['osm_rail_hsr_surface']});
                if (hits.some(f => f.properties['name:zh'] === '京沪高速线')) {
                    for (const type of ['mousedown','mouseup','click'])
                        canvas.dispatchEvent(new MouseEvent(type, {clientX: rect.left + x, clientY: rect.top + y, button: 0, bubbles: true, view: window}));
                    return true;
                }
            }
        }
        return false;
    })()""")
    assert clicked_nj, 'Failed to hit 京沪高速线 at Nanjing South'
    await wait("panel.querySelector('.line-facts') && panel.innerText.includes('京沪高速线')")

    # 5. Hong Kong West Kowloon z=14.5: cross-border tunnel & tracks render cleanly.
    await ev("clearMapSelection(); void map.jumpTo({center:toMapCoordinates([114.165,22.304]),zoom:14.5});")
    await wait("map.loaded() && map.queryRenderedFeatures({layers:['osm_rail_hsr_tunnel','osm_rail_yard']}).length >= 5")

    print("Verified OSM z=1..12 railway tiles: western trunks, Suzhou SIP & Nanjing South click cards, yards/platforms, and HK border.")


if __name__ == '__main__':
    asyncio.run(drive(sys.argv[1], check))
