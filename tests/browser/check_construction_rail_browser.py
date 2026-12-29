"""End-to-end Headless Chrome tests for optional Railways Under Construction dashed layer."""
import asyncio
import sys

from browser_driver import drive


async def check_construction_layer(ev, wait):
    try:
        # 1. Default OFF: zero lazy-load fetch on initial load!
        await ev("localStorage.removeItem('rails.showConstruction'); localStorage.removeItem('rails.theme'); true")
        init = await ev("({enabled: constructionRail.enabled, loaded: constructionRail.loaded, hasLayer: Boolean(map.getLayer('osm_construction_casing'))})")
        assert init == {'enabled': False, 'loaded': False, 'hasLayer': False}, init

        # 2. Enable via Map Settings dialog toggle -> lazy loads & renders dashed layers
        await ev("document.querySelector('#open-map-settings').click(); true")
        await wait("document.querySelector('#map-settings').open")
        await ev("""(() => {
          const cb = document.querySelector('#map-show-construction');
          cb.checked = true;
          cb.onchange();
        })()""")
        await wait("constructionRail.loaded && map.getLayer('osm_construction_casing') && map.getLayoutProperty('osm_construction_casing', 'visibility') === 'visible'")
        st = await ev("constructionRail.stats")
        assert st['enabled'] and st['loaded'] and st['features'] >= 500, st
        meta_txt = await ev("document.querySelector('#construction-rail-meta').textContent")
        assert '条在建线路' in meta_txt, meta_txt
        await ev("document.querySelector('#map-settings').close(); true")

        # 3. Theme adaptation (light -> dark -> light)
        await ev("themeControl.setPreference('light'); true")
        light_dash = await ev("map.getPaintProperty('osm_construction_dash', 'line-color')")
        assert light_dash == '#ffffff', light_dash
        await ev("themeControl.setPreference('dark'); true")
        dark_dash = await ev("map.getPaintProperty('osm_construction_dash', 'line-color')")
        assert dark_dash == '#0d131a', dark_dash

        # 4. Basemap round-trip: Blank keeps construction layer visible, Map restores cleanly
        await ev("document.querySelector('#blank-basemap').click(); true")
        await asyncio.sleep(0.2)
        vis_blank = await ev("map.getLayoutProperty('osm_construction_casing', 'visibility')")
        assert vis_blank == 'visible', vis_blank
        await ev("document.querySelector('#fast-basemap').click(); true")
        await asyncio.sleep(0.2)
        vis_fast = await ev("map.getLayoutProperty('osm_construction_casing', 'visibility')")
        assert vis_fast == 'visible', vis_fast

        # 5. Click-to-inspect popup on a real Yangtze River Delta construction corridor (沪渝蓉/通苏嘉甬)
        await ev("setPanelWindow('closed'); map.jumpTo({center: toMapCoordinates([120.65, 31.85]), zoom: 8.5}); true")
        await wait("map.queryRenderedFeatures({layers: ['osm_construction_casing']}).filter(f => f.properties?.name).length > 0")
        popup_info = await ev("""(() => {
          const feats = map.queryRenderedFeatures({layers: ['osm_construction_casing']}).filter(f => f.properties?.name);
          const f = feats[0];
          const coords = f.geometry.type === 'LineString' ? f.geometry.coordinates : f.geometry.coordinates[0];
          const mid = coords[coords.length >> 1];
          const pt = map.project(mid);
          const handled = constructionRail.handleMapClick({point: pt, lngLat: {lng: mid[0], lat: mid[1]}});
          const pop = document.querySelector('.construction-popup-card');
          return {
            handled,
            hasPopup: Boolean(pop),
            title: pop?.querySelector('strong')?.textContent || '',
            badge: pop?.querySelector('.construction-badge')?.textContent || '',
            meta: pop?.querySelector('.construction-popup-meta')?.textContent || '',
          };
        })()""")
        assert popup_info['handled'] and popup_info['hasPopup'] and popup_info['badge'] == '在建' and popup_info['title'], popup_info

        # 6. Keyboard shortcut U toggles OFF (closing popup) and back ON
        await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'u', bubbles: true})); true")
        await wait("map.getLayoutProperty('osm_construction_casing', 'visibility') === 'none'")
        assert await ev("!document.querySelector('.construction-popup-card')")
        await ev("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'u', bubbles: true})); true")
        await wait("map.getLayoutProperty('osm_construction_casing', 'visibility') === 'visible'")
        assert await ev("localStorage.getItem('rails.showConstruction') === 'true'")

        print(f'Desktop Construction Rail layer passed: {st["features"]} segments, popup={popup_info["title"]} ({popup_info["meta"]}).')
    finally:
        await ev("localStorage.removeItem('rails.showConstruction'); localStorage.removeItem('rails.theme'); constructionRail.closePopup();")


async def check_mobile_settings(ev, wait):
    try:
        await ev("themeControl.setPreference('dark'); document.querySelector('#open-map-settings').click(); true")
        await wait("document.querySelector('#map-settings').open")
        overflow = await ev("""(() => {
          const d = document.querySelector('#map-settings');
          const r = d.getBoundingClientRect();
          return {scrollW: d.scrollWidth, clientW: d.clientWidth, right: r.right, vw: window.innerWidth};
        })()""")
        assert overflow['scrollW'] <= overflow['clientW'] + 2 and overflow['right'] <= overflow['vw'] + 2, overflow
        await ev("document.querySelector('#map-settings').close(); true")
        print('Mobile (390x844) Construction Rail settings dialog zero-overflow verified OK.')
    finally:
        await ev("localStorage.removeItem('rails.theme');")


if __name__ == '__main__':
    port = sys.argv[1]
    asyncio.run(drive(port, check_construction_layer, viewport=(1440, 900)))
    asyncio.run(drive(port, check_mobile_settings, viewport=(390, 844)))
