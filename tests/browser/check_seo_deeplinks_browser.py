"""Verify SEO metadata, icon/social/crawler assets, shareable deep links, and copy-link UI."""
import asyncio
import sys
from urllib.parse import quote

from browser_driver import drive


def normalize_base(raw: str) -> str:
    return raw if raw.endswith('/') else raw + '/'


async def check_seo_and_interactive_share(ev, wait):
    default_title = await ev('document.title')
    assert '中国铁路实况' in default_title and 'RailLive' in default_title, default_title

    seo = await ev("""(async () => {
      const attr = (sel, name = 'content') => document.querySelector(sel)?.getAttribute(name) || '';
      const links = Array.from(document.querySelectorAll('link[rel]')).map(l => ({
        rel: l.getAttribute('rel'),
        href: l.getAttribute('href'),
        sizes: l.getAttribute('sizes'),
        type: l.getAttribute('type'),
      }));
      const ldRaw = document.querySelector('script[type="application/ld+json"]')?.textContent || '';
      const ld = JSON.parse(ldRaw);
      const assets = {};
      for (const path of [
        './favicon.ico',
        './favicon.svg',
        './favicon-96x96.png',
        './apple-touch-icon.png',
        './manifest.webmanifest',
        './og-cover.jpg',
        './robots.txt',
        './sitemap.xml',
      ]) {
        const res = await fetch(path, {cache: 'no-store'});
        const buf = await res.arrayBuffer();
        assets[path] = {
          status: res.status,
          type: res.headers.get('content-type') || '',
          bytes: buf.byteLength,
          text: path.endsWith('.txt') || path.endsWith('.xml') || path.endsWith('.webmanifest') || path.endsWith('.svg')
            ? new TextDecoder().decode(buf) : '',
        };
      }
      return {
        description: attr('meta[name="description"]'),
        themeColor: attr('meta[name="theme-color"]'),
        canonical: attr('link[rel="canonical"]', 'href'),
        hasShortcutIcon: Boolean(document.querySelector('link[rel="shortcut icon"]')),
        links,
        ogTitle: attr('meta[property="og:title"]'),
        ogImage: attr('meta[property="og:image"]'),
        ogWidth: attr('meta[property="og:image:width"]'),
        ogHeight: attr('meta[property="og:image:height"]'),
        twitterCard: attr('meta[name="twitter:card"]'),
        twitterImage: attr('meta[name="twitter:image"]'),
        ldTypes: (ld['@graph'] || []).map(node => node['@type']),
        assets,
      };
    })()""")

    assert len(seo['description']) >= 40, seo['description']
    assert seo['themeColor'] == '#236553', seo['themeColor']
    assert seo['canonical'] == 'https://raillive.anduinlab.com/', seo['canonical']
    assert not seo['hasShortcutIcon'], 'Legacy shortcut icon link must not be present'
    hrefs = {entry['href'] for entry in seo['links']}
    for expected_href in (
        './favicon.ico',
        './favicon.svg',
        './favicon-96x96.png',
        './apple-touch-icon.png',
        './manifest.webmanifest',
    ):
        assert expected_href in hrefs, (expected_href, hrefs)
    assert seo['ogTitle'] == default_title
    assert seo['ogImage'] == 'https://raillive.anduinlab.com/og-cover.jpg'
    assert (seo['ogWidth'], seo['ogHeight']) == ('1200', '630')
    assert seo['twitterCard'] == 'summary_large_image'
    assert seo['twitterImage'] == seo['ogImage']
    assert seo['ldTypes'] == ['WebSite', 'WebApplication'], seo['ldTypes']

    for path, info in seo['assets'].items():
        assert info['status'] == 200 and info['bytes'] > 40, (path, info)
    assert 'Sitemap: https://raillive.anduinlab.com/sitemap.xml' in seo['assets']['./robots.txt']['text']
    assert '<loc>https://raillive.anduinlab.com/</loc>' in seo['assets']['./sitemap.xml']['text']
    assert '<svg' in seo['assets']['./favicon.svg']['text']
    assert '"./favicon-96x96.png"' in seo['assets']['./manifest.webmanifest']['text']

    # Selecting a train updates URL, title, and renders a working share button without polluting <h2>.
    await ev("""window.__copiedText = null;
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: {writeText: async text => { window.__copiedText = text; }},
      });
      void search('G1006');""")
    await wait("panel.querySelector('h2')?.textContent==='G1006' && route.features.length>0")
    assert await ev("new URLSearchParams(location.search).get('train')==='G1006'")
    train_title = await ev('document.title')
    assert train_title.startswith('G1006（') and train_title.endswith('· 中国铁路实况'), train_title

    await ev("panel.querySelector('.share-link').click()")
    await wait("panel.querySelector('.share-link')?.dataset.copied==='true'")
    assert await ev("panel.querySelector('.share-link').textContent==='已复制'")
    assert await ev("window.__copiedText===location.href && window.__copiedText.includes('train=G1006')")

    # Clearing selection restores default title and removes entity query params.
    await ev('clearMapSelection()')
    assert await ev('document.title') == default_title
    assert await ev("location.search===''")


async def main(raw_base: str):
    base = normalize_base(raw_base)
    await drive(base, check_seo_and_interactive_share)

    # Cold-start deep link: multi-number train (?train=Z164/Z165)
    async def check_train_deeplink(ev, wait):
        await wait("panel.querySelector('h2')?.textContent==='Z164/Z165' && route.features.length>0")
        assert await ev("new URLSearchParams(location.search).get('train')==='Z164/Z165'")
        assert (await ev('document.title')).startswith('Z164/Z165（')

    await drive(f"{base}?train={quote('Z164/Z165', safe='')}", check_train_deeplink)

    # Cold-start deep link: Chinese station name (?station=上海虹桥)
    async def check_station_name_deeplink(ev, wait):
        await wait("panel.querySelector('h2')?.textContent==='上海虹桥' && selectedStation?.properties.name==='上海虹桥' && !map.isMoving()")
        assert await ev("document.title==='上海虹桥站 · 中国铁路实况'")
        assert await ev("new URLSearchParams(location.search).get('station')==='上海虹桥'")
        assert await ev("map.getZoom()>=11")

    await drive(f"{base}?station={quote('上海虹桥')}", check_station_name_deeplink)

    # Cold-start deep link: lowercase telegraph code (?station=ohh -> 苏州北)
    async def check_station_code_deeplink(ev, wait):
        await wait("panel.querySelector('h2')?.textContent==='苏州北' && document.querySelector('#panel .station-tabs') && !map.isMoving()")
        assert await ev("document.title==='苏州北站 · 中国铁路实况'")
        assert await ev("new URLSearchParams(location.search).get('station')==='苏州北'")

    await drive(f"{base}?station=ohh", check_station_code_deeplink)

    # Cold-start deep link: line alias (?line=京沪高铁 -> 京沪高速线) with explicit ?view= preserved
    async def check_line_alias_deeplink(ev, wait):
        await wait("panel.querySelector('h2')?.textContent==='京沪高速线' && route.features.some(f=>f.properties.railway) && !map.isMoving()")
        assert await ev("document.title==='京沪高速线 · 中国铁路实况'")
        assert await ev("new URLSearchParams(location.search).get('line')==='京沪高速线'")
        assert await ev("new URLSearchParams(location.search).get('view')==='117.2,36.6,7'")
        assert await ev("Math.abs(map.getZoom()-7)<0.2")

    await drive(f"{base}?line={quote('京沪高铁')}&view=117.2,36.6,7", check_line_alias_deeplink)

    # Cold-start JSON-LD SearchAction query (?q=北京)
    async def check_search_query_deeplink(ev, wait):
        await wait("panel.querySelector('h2')?.textContent==='搜索结果' && panel.querySelectorAll('.result').length>0")
        assert await ev("!panel.querySelector('.share-link')")

    await drive(f"{base}?q={quote('北京')}", check_search_query_deeplink)
    print('SEO head, icons, social preview, robots/sitemap, and train/station/line deep links passed.')


if __name__ == '__main__':
    asyncio.run(main(sys.argv[1]))
