"""Verify static/dynamic SEO directory, line & station landing pages, internal link mesh, and expanded sitemap."""
import asyncio
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from browser_driver import drive


def normalize_base(raw: str) -> str:
    return raw if raw.endswith('/') else raw + '/'


def verify_http_endpoints(base_url: str):
    # Verify expanded sitemap XML structure and URL inventory.
    with urllib.request.urlopen(base_url + 'sitemap.xml') as resp:
        assert resp.status == 200
        xml_bytes = resp.read()
    root = ET.fromstring(xml_bytes)
    ns = {'sm': 'http://www.sitemaps.org/schemas/sitemap/0.9'}
    urls = [loc.text for loc in root.findall('sm:url/sm:loc', ns)]
    lastmods = [lm.text for lm in root.findall('sm:url/sm:lastmod', ns)]
    assert len(urls) >= 440, f'Expected >=440 URLs in sitemap.xml, got {len(urls)}'
    assert len(urls) == len(set(urls)), 'Duplicate <loc> entries in sitemap.xml'
    assert urls[0] == 'https://raillive.anduinlab.com/'
    assert urls[1] == 'https://raillive.anduinlab.com/directory/'
    assert any(u.startswith('https://raillive.anduinlab.com/lines/') and u.endswith('.html') for u in urls)
    assert 'https://raillive.anduinlab.com/stations/AOH.html' in urls
    assert 'https://raillive.anduinlab.com/stations/VNP.html' in urls
    assert 'https://raillive.anduinlab.com/stations/IZQ.html' in urls
    assert len(lastmods) == len(urls) and all(len(d) == 10 for d in lastmods)

    # Verify HEAD request and 404 behavior on landing page endpoints.
    for rel in ('directory/', 'stations/AOH.html'):
        req = urllib.request.Request(base_url + rel, method='HEAD')
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            assert 'text/html' in (resp.headers.get('Content-Type') or '')

    try:
        urllib.request.urlopen(base_url + 'stations/ZZ9.html')
        raise AssertionError('Unknown station page should return 404')
    except urllib.error.HTTPError as err:
        assert err.code == 404, err.code


async def check_funnel(ev, wait):
    # 1. Homepage about-panel exposes direct crawler link to ./directory/
    dir_href = await ev("document.querySelector('#about-panel a[href=\"./directory/\"]')?.getAttribute('href') || ''")
    assert dir_href == './directory/', dir_href
    await ev("document.querySelector('#about-panel a[href=\"./directory/\"]').click()")

    # 2. Directory hub page (/directory/)
    await wait(
        "location.pathname.endsWith('/directory/') && document.readyState === 'complete'"
        " && document.querySelector('#stations .station-item') !== null"
    )
    dir_check = await ev("""(() => {
      const ld = JSON.parse(document.querySelector('script[type="application/ld+json"]').textContent);
      const topbarBg = getComputedStyle(document.querySelector('.topbar')).backgroundColor;
      const lineLinks = Array.from(document.querySelectorAll('a[href^="../lines/"]'));
      const stationLinks = Array.from(document.querySelectorAll('a[href^="../stations/"]'));
      const jinghu = lineLinks.find(a => a.textContent.trim() === '京沪高速线');
      return {
        title: document.title,
        canonical: document.querySelector('link[rel="canonical"]')?.getAttribute('href'),
        hasShortcutIcon: Boolean(document.querySelector('link[rel="shortcut icon"]')),
        ldTypes: (ld['@graph'] || []).map(x => x['@type']),
        topbarBg,
        lineCount: lineLinks.length,
        stationCount: stationLinks.length,
        jinghuHref: jinghu?.getAttribute('href') || '',
      };
    })()""")
    assert '全国主要铁路线路与客运枢纽车站目录' in dir_check['title'], dir_check['title']
    assert dir_check['canonical'] == 'https://raillive.anduinlab.com/directory/'
    assert not dir_check['hasShortcutIcon']
    assert dir_check['ldTypes'] == ['BreadcrumbList', 'CollectionPage'], dir_check['ldTypes']
    assert dir_check['topbarBg'] == 'rgb(23, 61, 54)', f"External seo.css not applied: {dir_check['topbarBg']}"
    assert dir_check['lineCount'] >= 240, dir_check['lineCount']
    assert dir_check['stationCount'] == 200, dir_check['stationCount']
    assert dir_check['jinghuHref'].startswith('../lines/') and dir_check['jinghuHref'].endswith('.html')

    # 3. Navigate from /directory/ -> 京沪高速线 landing page (/lines/<slug>.html)
    await ev("""Array.from(document.querySelectorAll('a[href^="../lines/"]'))
      .find(a => a.textContent.trim() === '京沪高速线').click()""")
    await wait(
        "location.pathname.includes('/lines/') && document.readyState === 'complete'"
        " && document.querySelector('h1')?.textContent.includes('京沪高速线')"
    )
    line_check = await ev("""(() => {
      const ld = JSON.parse(document.querySelector('script[type="application/ld+json"]').textContent);
      const topbarBg = getComputedStyle(document.querySelector('.topbar')).backgroundColor;
      const aohLink = document.querySelector('a[href="../stations/AOH.html"]');
      const ctaHref = document.querySelector('.cta-button')?.getAttribute('href') || '';
      return {
        title: document.title,
        subtitle: document.querySelector('.subtitle')?.textContent || '',
        canonical: document.querySelector('link[rel="canonical"]')?.getAttribute('href') || '',
        ldTypes: (ld['@graph'] || []).map(x => x['@type']),
        topbarBg,
        rows: document.querySelectorAll('tbody tr').length,
        aohText: aohLink?.textContent.trim() || '',
        ctaHref,
      };
    })()""")
    assert '京沪高速线（京沪高铁）' in line_check['title'], line_check['title']
    assert '京沪高铁' in line_check['subtitle'], line_check['subtitle']
    assert line_check['canonical'].startswith('https://raillive.anduinlab.com/lines/')
    assert line_check['ldTypes'] == ['BreadcrumbList', 'WebPage']
    assert line_check['topbarBg'] == 'rgb(23, 61, 54)'
    assert line_check['rows'] >= 20, line_check['rows']
    assert line_check['aohText'] == '上海虹桥'
    assert '../?line=' in line_check['ctaHref']

    # 4. Navigate from 京沪高速线 -> 上海虹桥站 landing page (/stations/AOH.html)
    await ev('document.querySelector(\'a[href="../stations/AOH.html"]\').click()')
    await wait(
        "location.pathname.endsWith('/stations/AOH.html') && document.readyState === 'complete'"
        " && document.querySelector('h1')?.textContent.includes('上海虹桥站')"
    )
    st_check = await ev("""(() => {
      const ld = JSON.parse(document.querySelector('script[type="application/ld+json"]').textContent);
      const stationNode = (ld['@graph'] || []).find(x => x['@type'] === 'TrainStation');
      const topbarBg = getComputedStyle(document.querySelector('.topbar')).backgroundColor;
      const trainLinks = document.querySelectorAll('a[href^="../?train="]');
      const lineLinks = document.querySelectorAll('a[href^="../lines/"]');
      const factsText = document.querySelector('.facts')?.textContent || '';
      const lineRows = Array.from(document.querySelectorAll('table')[0]?.querySelectorAll('tbody tr') || []).map(tr =>
        Array.from(tr.querySelectorAll('td')).slice(0, 2).map(td => td.textContent.trim())
      );
      return {
        title: document.title,
        canonical: document.querySelector('link[rel="canonical"]')?.getAttribute('href') || '',
        topbarBg,
        identifier: stationNode?.identifier,
        hasGeo: Boolean(stationNode?.geo?.latitude && stationNode?.geo?.longitude),
        trainLinkCount: trainLinks.length,
        lineLinkCount: lineLinks.length,
        factsText,
        lineRows,
        ctaHref: document.querySelector('.cta-button')?.getAttribute('href') || '',
      };
    })()""")
    assert '上海虹桥站' in st_check['title'] and '(AOH)' not in st_check['title'] and '（AOH）' in st_check['title']
    assert st_check['canonical'] == 'https://raillive.anduinlab.com/stations/AOH.html'
    assert st_check['topbarBg'] == 'rgb(23, 61, 54)'
    assert st_check['identifier'] == 'AOH'
    assert st_check['hasGeo'], 'Reference station AOH should expose GeoCoordinates in TrainStation JSON-LD'
    assert 15 <= st_check['trainLinkCount'] <= 24, st_check['trainLinkCount']
    assert st_check['lineLinkCount'] >= 2, st_check['lineLinkCount']
    assert '普速 0' in st_check['factsText'], f"AOH should not miscount Dec-28 HSR T/K as conventional: {st_check['factsText']}"
    row_by_line = dict(st_check['lineRows'])
    assert row_by_line.get('京沪高速线') == '高速铁路', f"Unexpected line railType on AOH SEO page: {st_check['lineRows']}"
    assert st_check['ctaHref'].startswith('../?station=')

    # 4b. Verify manual Dark Theme preference from localStorage applies cleanly on SEO landing pages
    await ev("localStorage.setItem('rails.theme', 'dark'); location.reload()")
    await wait(
        "document.readyState === 'complete' && document.documentElement.dataset.theme === 'dark'"
        " && document.querySelector('h1')?.textContent.includes('上海虹桥站')"
    )
    dark_seo = await ev("({bg: getComputedStyle(document.documentElement).backgroundColor, topbar: getComputedStyle(document.querySelector('.topbar')).backgroundColor})")
    assert dark_seo['bg'] == 'rgb(13, 19, 26)' and dark_seo['topbar'] == 'rgb(14, 40, 35)', dark_seo
    await ev("localStorage.removeItem('rails.theme'); location.reload()")
    await wait(
        "document.readyState === 'complete' && !document.documentElement.dataset.theme"
        " && document.querySelector('h1')?.textContent.includes('上海虹桥站')"
    )

    # 5. Click CTA button on /stations/AOH.html -> interactive map opens directly on 上海虹桥!
    await ev("document.querySelector('.cta-button').click()")
    await wait("document.body?.dataset.mapReady==='true' && panel.querySelector('h2')?.textContent==='上海虹桥' && selectedStation?.properties.name==='上海虹桥' && !map.isMoving()")
    assert await ev("document.title==='上海虹桥站 · 中国铁路实况'")
    assert await ev("new URLSearchParams(location.search).get('station')==='上海虹桥'")


async def main(raw_base: str):
    base = normalize_base(raw_base)
    http_base = base if base.startswith(('http://', 'https://')) else f'http://127.0.0.1:{base}'
    verify_http_endpoints(http_base)
    await drive(raw_base, check_funnel)
    print('SEO directory, line & station landing pages, internal link mesh, and expanded sitemap passed.')


if __name__ == '__main__':
    asyncio.run(main(sys.argv[1]))
