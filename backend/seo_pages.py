"""Compile and dynamically serve static SEO landing pages and the expanded XML sitemap."""
from contextlib import closing
from functools import lru_cache
import hashlib
from html import escape
import json
from pathlib import Path
import re
import sqlite3

from server import DB, GRAPH, line_details, query_catalog, station_details
from train_classes import is_emu_train_number, trip_first_days

SITE_ORIGIN = "https://raillive.anduinlab.com"
SITE_NAME = "中国铁路实况 · RailLive"
OG_IMAGE = f"{SITE_ORIGIN}/og-cover.jpg"
TOP_STATION_LIMIT = 200
MIN_REGULAR_LINE_STATIONS = 30
MAX_FULL_LINE_STATIONS = 48
SAMPLE_TRAIN_LIMIT = 15
EXCLUDED_LINE_TAGS = ("联络线", "疏解线", "动车走形线", "动走线")
IRI_UNSAFE_RE = re.compile(r'[\x00-\x20"#%<>?\\^`{|}&=+]')

TYPE_LABELS = {
    "high": "高速铁路",
    "fast": "快速与城际铁路",
    "mixed": "客货混合快速线",
    "regular": "普速铁路干线",
    "link": "联络线",
    "ferry": "铁路渡轮",
    "LINK": "联络线",
    "I": "高速铁路",
    "K": "快速与城际铁路",
    "P": "普速铁路",
}

KIND_LABELS = {
    "origin": "始发",
    "through": "途经",
    "terminal": "终到",
}


def h(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def q(value: str) -> str:
    """Encode query values as valid HTML5 UTF-8 IRI parameters without 3x CJK percent expansion."""
    return IRI_UNSAFE_RE.sub(lambda m: f"%{ord(m.group(0)):02X}", str(value))


def json_ld_script(graph_nodes: list[dict]) -> str:
    payload = json.dumps(
        {"@context": "https://schema.org", "@graph": graph_nodes},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    return f'<script type="application/ld+json">{payload}</script>'


def format_clock(raw: str | None) -> str:
    if not raw:
        return "—"
    parts = str(raw).split(":")
    if len(parts) < 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        return str(raw)
    days, hour = divmod(int(parts[0]), 24)
    label = f"{hour:02d}:{int(parts[1]):02d}"
    return f"{label} (+{days}日)" if days > 0 else label


def clock_sort_key(train: dict) -> tuple[int, str]:
    raw = train.get("departure") or train.get("arrival") or ""
    parts = str(raw).split(":")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        seconds = int(parts[0]) * 3600 + int(parts[1]) * 60 + (int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0)
        return (seconds, str(train.get("number") or ""))
    return (999999, str(train.get("number") or ""))


def is_hsr_train(number: str, first_day: str = "") -> bool:
    return is_emu_train_number(number, first_day)


@lru_cache(maxsize=1)
def _cached_trip_first_days() -> dict[str, str]:
    with closing(sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True)) as db:
        return trip_first_days(db)


def colloquial_line_aliases(name: str, raw_aliases: list[str] | tuple[str, ...]) -> list[str]:
    seen = {name}
    result = []

    def add(candidate: str):
        candidate = (candidate or "").strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            result.append(candidate)

    if name.endswith("高速线") and len(name) > 3:
        add(name[:-3] + "高铁")
        add(name[:-3] + "高速铁路")
    elif name.endswith("客专线") and len(name) > 3:
        add(name[:-3] + "高铁")
        add(name[:-3] + "客运专线")
    elif name.endswith("城际线") and len(name) > 3:
        add(name[:-3] + "城际铁路")
    for alias in raw_aliases or ():
        add(alias)
    return result


def fetch_all_catalog(kind: str) -> list[dict]:
    rows = []
    page = 1
    while True:
        batch = query_catalog(kind, {"page": [str(page)]})
        rows.extend(batch["rows"])
        if page >= batch["pages"]:
            break
        page += 1
    return rows


def should_include_line(row: dict) -> bool:
    line_id = str(row.get("id") or "")
    name = str(row.get("name") or "")
    stations = row.get("stations") or 0
    kind = row.get("type")
    if line_id.startswith("map:") or stations < 3:
        return False
    if any(tag in name for tag in EXCLUDED_LINE_TAGS):
        return False
    if kind in ("high", "fast", "mixed"):
        return True
    return kind == "regular" and stations >= MIN_REGULAR_LINE_STATIONS


def make_line_slug(line_id: str, taken: set[str]) -> str:
    if re.fullmatch(r"[0-9a-f]{32}", line_id):
        for width in range(12, 33, 4):
            candidate = line_id[:width]
            if candidate not in taken:
                return candidate
    digest = hashlib.sha1(line_id.encode("utf-8")).hexdigest()
    for width in range(10, 31, 4):
        candidate = f"s-{digest[:width]}"
        if candidate not in taken:
            return candidate
    return f"s-{digest}"


@lru_cache(maxsize=1)
def target_lastmod() -> str:
    with closing(sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True)) as db:
        meta = json.loads(db.execute("SELECT json FROM metadata").fetchone()[0])
    feed = str(meta.get("feed_version") or "")
    return str(
        meta.get("raillive_target_date")
        or (f"{feed[:4]}-{feed[4:6]}-{feed[6:]}" if len(feed) == 8 and feed.isdigit() else "")
    )


@lru_cache(maxsize=1)
def seo_index() -> dict:
    all_lines = [row for row in fetch_all_catalog("lines") if should_include_line(row)]
    type_rank = {"high": 0, "fast": 1, "mixed": 1, "regular": 2}
    all_lines.sort(key=lambda r: (type_rank.get(r.get("type"), 9), -(r.get("stations") or 0), r["name"], str(r["id"])))

    taken_slugs: set[str] = set()
    lines = []
    lines_by_slug: dict[str, dict] = {}
    line_slug_by_key: dict[str, str] = {}
    for row in all_lines:
        line_id = str(row["id"])
        slug = make_line_slug(line_id, taken_slugs)
        taken_slugs.add(slug)
        entry = {**row, "slug": slug}
        lines.append(entry)
        lines_by_slug[slug] = entry
        line_slug_by_key[line_id] = slug
        line_slug_by_key.setdefault(row["name"], slug)
        eid = GRAPH.eid_for.get(row["name"])
        if eid:
            line_slug_by_key.setdefault(eid, slug)

    station_candidates = [
        row
        for row in fetch_all_catalog("stations")
        if re.fullmatch(r"[A-Z0-9]{3}", str(row.get("id") or "")) and (row.get("total") or 0) > 0
    ]
    stations = station_candidates[:TOP_STATION_LIMIT]
    stations_by_code = {str(row["id"]): row for row in stations}
    name_counts: dict[str, int] = {}
    for row in stations:
        name_counts[row["name"]] = name_counts.get(row["name"], 0) + 1
    station_code_by_name = {
        row["name"]: str(row["id"])
        for row in stations
        if name_counts[row["name"]] == 1
    }

    return {
        "lines": lines,
        "lines_by_slug": lines_by_slug,
        "line_slug_by_key": line_slug_by_key,
        "stations": stations,
        "stations_by_code": stations_by_code,
        "station_code_by_name": station_code_by_name,
    }


def render_shell(
    *,
    title: str,
    description: str,
    canonical_path: str,
    css_href: str,
    root_prefix: str,
    breadcrumbs: list[tuple[str, str | None]],
    json_ld_nodes: list[dict],
    body_html: str,
) -> str:
    canonical = f"{SITE_ORIGIN}{canonical_path}"
    crumb_items = []
    crumb_ld = []
    for pos, (label, href) in enumerate(breadcrumbs, 1):
        if href:
            crumb_items.append(f'<li><a href="{h(href)}">{h(label)}</a></li>')
        else:
            crumb_items.append(f'<li aria-current="page">{h(label)}</li>')
        item_url = canonical if href is None else (
            f"{SITE_ORIGIN}/" if href == root_prefix else f"{SITE_ORIGIN}/directory/"
        )
        crumb_ld.append({
            "@type": "ListItem",
            "position": pos,
            "name": label,
            "item": item_url,
        })
    ld_html = json_ld_script([
        {"@type": "BreadcrumbList", "itemListElement": crumb_ld},
        *json_ld_nodes,
    ])
    lastmod = target_lastmod()
    snapshot_note = f"运行图基准日：{h(lastmod)} · " if lastmod else ""
    return (
        '<!doctype html>\n<html lang="zh-CN">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'self\'; style-src \'self\'; img-src \'self\' data:">\n'
        f"<title>{h(title)}</title>\n"
        f'<meta name="description" content="{h(description)}">\n'
        '<meta name="theme-color" content="#236553">\n'
        f'<link rel="canonical" href="{h(canonical)}">\n'
        f'<link rel="icon" href="{h(root_prefix)}favicon.ico" sizes="48x48">\n'
        f'<link rel="icon" href="{h(root_prefix)}favicon.svg" type="image/svg+xml">\n'
        f'<link rel="icon" type="image/png" href="{h(root_prefix)}favicon-96x96.png" sizes="96x96">\n'
        f'<link rel="apple-touch-icon" href="{h(root_prefix)}apple-touch-icon.png" sizes="180x180">\n'
        f'<link rel="manifest" href="{h(root_prefix)}manifest.webmanifest">\n'
        '<meta property="og:type" content="website">\n'
        '<meta property="og:locale" content="zh_CN">\n'
        f'<meta property="og:site_name" content="{h(SITE_NAME)}">\n'
        f'<meta property="og:title" content="{h(title)}">\n'
        f'<meta property="og:description" content="{h(description)}">\n'
        f'<meta property="og:url" content="{h(canonical)}">\n'
        f'<meta property="og:image" content="{h(OG_IMAGE)}">\n'
        '<meta property="og:image:width" content="1200">\n'
        '<meta property="og:image:height" content="630">\n'
        '<meta name="twitter:card" content="summary_large_image">\n'
        f"{ld_html}\n"
        f'<script src="{h(css_href.removesuffix("seo.css") + "seo-theme.js")}"></script>\n'
        f'<link rel="stylesheet" href="{h(css_href)}">\n'
        "</head>\n<body>\n"
        '<header class="topbar"><div class="topbar-inner">'
        f'<a class="brand" href="{h(root_prefix)}"><span class="brand-dot" aria-hidden="true"></span>中国铁路实况 · RailLive</a>'
        '<nav class="topnav" aria-label="站点导航">'
        f'<a href="{h(root_prefix)}">实时列车地图</a>'
        f'<a href="{h(root_prefix)}directory/">全国站线索引</a>'
        "</nav></div></header>\n"
        '<main class="container">\n'
        f'<ol class="breadcrumbs" aria-label="面包屑导航">{"".join(crumb_items)}</ol>\n'
        f"{body_html}\n"
        "</main>\n"
        '<footer class="footer"><div class="footer-inner">'
        f"<p>{snapshot_note}本项目为个人非商业开源技术实验，与中国国家铁路集团有限公司及铁路 12306 无任何关联；数据基于时刻表与路网资料推演，仅供铁路研究与一般性参考，实际开行与正晚点请以车站公告及铁路 12306 为准。</p>"
        f'<p><a href="{h(root_prefix)}">返回实时地图</a> · <a href="{h(root_prefix)}directory/">全国主要铁路线路与客运枢纽站目录</a> · <a target="_blank" rel="noopener" href="https://github.com/Anduin2017/RailLive/blob/master/THIRD_PARTY.md">数据来源与许可</a> · <a target="_blank" rel="noopener" href="https://github.com/Anduin2017/RailLive/issues">版权与数据撤下</a></p>'
        "</div></footer>\n</body>\n</html>\n"
    )


def format_length(length) -> str:
    if isinstance(length, (int, float)):
        return f"{length:g} km"
    return str(length) if length else "—"


def render_directory_page() -> str:
    idx = seo_index()
    lines = idx["lines"]
    stations = idx["stations"]
    groups = [
        ("hsr", "高速铁路干线与专线", "设计时速 250–350 km/h 级高速铁路与客运专线。", [r for r in lines if r.get("type") == "high"]),
        ("fast", "快速与城际铁路", "设计时速 160–200 km/h 级快速铁路、城际铁路与客货快线。", [r for r in lines if r.get("type") in ("fast", "mixed")]),
        ("regular", "主要普速铁路干线", f"设站 {MIN_REGULAR_LINE_STATIONS} 座及以上的跨区域与区域普速铁路干线。", [r for r in lines if r.get("type") == "regular"]),
    ]

    sections_html = []
    for anchor, heading, note, items in groups:
        rows_html = []
        for item in items:
            aliases = colloquial_line_aliases(item["name"], item.get("aliases") or ())
            alias_note = f' <span class="muted">（{h(aliases[0])}）</span>' if aliases else ""
            span = " — ".join(x for x in (item.get("origin"), item.get("destination")) if x) or "—"
            rows_html.append(
                f'<tr><td class="lead"><a href="../lines/{h(item["slug"])}.html">{h(item["name"])}</a>{alias_note}</td>'
                f"<td>{h(span)}</td>"
                f'<td class="num">{h(item.get("stations") or "—")}</td>'
                f'<td class="num">{h(format_length(item.get("length")))}</td>'
                f"<td>{h(item.get('speed') or '—')}</td>"
                f'<td><a href="../?line={h(q(item["name"]))}">地图</a></td></tr>'
            )
        sections_html.append(
            f'<section id="{anchor}" class="card">'
            f"<h2>{h(heading)}（{len(items)} 条）</h2>"
            f'<p class="section-note">{h(note)}</p>'
            '<div class="table-wrap"><table><thead>'
            '<tr><th>线路名称</th><th>起讫车站</th><th class="num">设站</th><th class="num">里程</th><th>设计时速</th><th>推演</th></tr>'
            f"</thead><tbody>{''.join(rows_html)}</tbody></table></div></section>"
        )

    station_cards = [
        f'<div class="station-item"><a href="../stations/{h(st["id"])}.html">{h(st["name"])}站</a>'
        f'<span class="station-meta">{h(st["id"])} · {h(st["total"])} 班</span></div>'
        for st in stations
    ]

    title = f"全国主要铁路线路与客运枢纽车站目录（{len(lines)} 条干线 · {len(stations)} 座枢纽站） · {SITE_NAME}"
    description = (
        f"中国铁路实况（RailLive）全国站线索引目录：收录 {len(lines)} 条高速铁路、城际快速铁路与主要普速干线沿线车站里程表，"
        f"以及全国车次最密集的 {len(stations)} 座客运枢纽火车站列车时刻表、接入线路与实时地图入口。"
    )
    body = (
        '<section class="hero"><div class="hero-head"><div>'
        "<h1>全国主要铁路线路与客运枢纽站目录</h1>"
        '<p class="subtitle">覆盖全国高铁专线、城际快线、主要普速干线及核心客运枢纽站的静态资料索引，任意条目均可一键跳转至实时列车推演地图。</p>'
        '</div><a class="cta-button" href="../">打开全国实时列车地图 →</a></div>'
        '<dl class="facts">'
        f"<div><dt>收录核心线路</dt><dd>{len(lines)} 条铁路干线</dd></div>"
        f"<div><dt>高速 / 快速城际</dt><dd>{len(groups[0][3])} 条高铁 · {len(groups[1][3])} 条快速线</dd></div>"
        f"<div><dt>普速铁路干线</dt><dd>{len(groups[2][3])} 条主要干线</dd></div>"
        f"<div><dt>核心客运枢纽站</dt><dd>全国前 {len(stations)} 座枢纽车站</dd></div>"
        '</dl><nav class="jump-nav" aria-label="目录分区跳转">'
        f'<a href="#hsr">高速铁路（{len(groups[0][3])}）</a>'
        f'<a href="#fast">快速与城际（{len(groups[1][3])}）</a>'
        f'<a href="#regular">普速干线（{len(groups[2][3])}）</a>'
        f'<a href="#stations">客运枢纽车站（{len(stations)}）</a>'
        "</nav></section>\n"
        + "\n".join(sections_html)
        + f'\n<section id="stations" class="card"><h2>全国主要客运枢纽火车站（Top {len(stations)}）</h2>'
        '<p class="section-note">按图定收录到发班次规模排序，点击车站可查看电报码、接入铁路线、代表车次时刻表与实时车站到发看板。</p>'
        f'<div class="station-grid">{"".join(station_cards)}</div></section>'
    )

    return render_shell(
        title=title,
        description=description,
        canonical_path="/directory/",
        css_href="./seo.css",
        root_prefix="../",
        breadcrumbs=[("中国铁路实况", "../"), ("站线索引", None)],
        json_ld_nodes=[{
            "@type": "CollectionPage",
            "name": "全国主要铁路线路与客运枢纽站目录",
            "url": f"{SITE_ORIGIN}/directory/",
            "inLanguage": "zh-CN",
            "isPartOf": {"@id": f"{SITE_ORIGIN}/#website"},
        }],
        body_html=body,
    )


def station_href(station_id: str | None, name: str, idx: dict) -> tuple[str, bool]:
    if station_id and station_id in idx["stations_by_code"]:
        return (f"../stations/{station_id}.html", True)
    mapped = idx["station_code_by_name"].get(name)
    if mapped:
        return (f"../stations/{mapped}.html", True)
    target = station_id if (station_id and re.fullmatch(r"[A-Z0-9]{3}", str(station_id))) else q(name)
    return (f"../?station={target}", False)


def select_line_display_points(points: list[dict], kind_key: str) -> tuple[list[tuple[int, dict]], bool]:
    indexed = list(enumerate(points, 1))
    if kind_key in ("high", "fast") or len(indexed) <= MAX_FULL_LINE_STATIONS:
        return indexed, False
    # For long conventional trunks with 100-250 passing/freight sidings, retain
    # all passenger timetable stops plus both endpoints.
    passenger = [
        (pos, pt)
        for pos, pt in indexed
        if pos in (1, len(indexed)) or re.fullmatch(r"[A-Z0-9]{3}", str(pt.get("stationId") or ""))
    ]
    if len(passenger) >= 12 and len(passenger) < len(indexed):
        if len(passenger) > MAX_FULL_LINE_STATIONS:
            keep = []
            seen = set()
            for slot in range(MAX_FULL_LINE_STATIONS):
                i = round(slot * (len(passenger) - 1) / (MAX_FULL_LINE_STATIONS - 1))
                if i not in seen:
                    seen.add(i)
                    keep.append(passenger[i])
            return keep, True
        return passenger, True
    keep = []
    seen = set()
    for slot in range(MAX_FULL_LINE_STATIONS):
        i = round(slot * (len(indexed) - 1) / (MAX_FULL_LINE_STATIONS - 1))
        if i not in seen:
            seen.add(i)
            keep.append(indexed[i])
    return keep, True


def render_line_page(db: sqlite3.Connection, slug: str) -> str | None:
    idx = seo_index()
    summary = idx["lines_by_slug"].get(slug)
    if not summary:
        return None
    details = line_details(db, str(summary["id"]))
    if not details:
        return None

    name = details.get("name") or summary["name"]
    aliases = colloquial_line_aliases(name, summary.get("aliases") or ())
    kind_key = summary.get("type") or details.get("railType") or "regular"
    kind_label = TYPE_LABELS.get(kind_key, "铁路线路")
    badge_class = f"badge badge-{summary.get('type') or 'regular'}"

    points = details.get("points") or []
    display_points, points_filtered = select_line_display_points(points, str(summary.get("type") or ""))
    origin = points[0]["name"] if points else (summary.get("origin") or "—")
    destination = points[-1]["name"] if points else (summary.get("destination") or "—")
    facts = details.get("facts") or {}
    infra = details.get("infrastructure") or {}
    speed = facts.get("designSpeed") or summary.get("speed") or infra.get("design_speed") or "—"
    length_str = format_length(facts.get("lengthKm") or summary.get("length"))
    tracks_info = " · ".join(x for x in (infra.get("lines"), infra.get("electrification")) if x) or "—"

    alias_title = f"（{aliases[0]}）" if aliases else ""
    title = f"{name}{alias_title}沿线车站、里程表与实时列车地图 · {SITE_NAME}"
    alias_desc = f"（又称{'、'.join(aliases[:2])}）" if aliases else ""
    description = (
        f"{name}{alias_desc}属于{kind_label}，连接{origin}至{destination}，共设 {len(points)} 座车站"
        + (f"，全长 {length_str}" if length_str != "—" else "")
        + (f"，设计时速 {speed}" if speed != "—" else "")
        + "。查看完整沿线车站顺序、里程及实时在线运行列车位置推演。"
    )

    sections = details.get("sections") or []
    sections_card = ""
    if sections:
        sec_items = []
        for sec in sections:
            sec_id = str(sec.get("id") or "")
            sec_label = str(sec.get("label") or sec_id)
            sec_slug = idx["line_slug_by_key"].get(sec_id) or idx["line_slug_by_key"].get(sec_label)
            href = f"../lines/{sec_slug}.html" if sec_slug else f"../?line={q(sec_label)}"
            sec_items.append(f'<li><a href="{h(href)}">{h(sec_label)}</a></li>')
        sections_card = (
            f'<section class="card"><h2>线路组成区段（{len(sections)} 段）</h2>'
            f'<ul class="inline-list">{"".join(sec_items)}</ul></section>\n'
        )

    station_rows_html = []
    hub_links_count = 0
    for pos, pt in display_points:
        pt_name = pt.get("name") or "—"
        pt_id = pt.get("stationId")
        has_code = bool(pt_id and re.fullmatch(r"[A-Z0-9]{3}", str(pt_id)))
        href, is_hub = station_href(pt_id, pt_name, idx)
        if is_hub:
            hub_links_count += 1
        code_note = f' <span class="muted">{h(pt_id)}</span>' if has_code else ""
        region = h(pt.get("region") or pt.get("section") or "—")
        if is_hub:
            map_key = pt_id if has_code else q(pt_name)
            region_cell = f'{region} · <a href="../?station={h(map_key)}">地图</a>'
        else:
            region_cell = region
        station_rows_html.append(
            f'<tr><td class="num">{pos}</td>'
            f'<td class="lead"><a href="{h(href)}">{h(pt_name)}</a>{code_note}</td>'
            f'<td class="num">{h(pt.get("mileage") or "—")}</td>'
            f"<td>{region_cell}</td></tr>"
        )

    subtitle_parts = [f"{origin} — {destination}"]
    if aliases:
        subtitle_parts.append("简称 / 别称：" + "、".join(aliases[:3]))
    if hub_links_count:
        subtitle_parts.append(f"沿线含 {hub_links_count} 座核心客运枢纽站")

    line_q = h(q(name))
    table_heading = (
        f"{h(name)}主要客运车站与里程表（展示 {len(display_points)} / 全线 {len(points)} 站）"
        if points_filtered
        else f"{h(name)}沿线车站与里程表（共 {len(points)} 站）"
    )
    table_note = (
        "已优先展示办理客运业务的图定车站及起讫站；含会让站、货运站在内的全线完整站序请打开实时地图查看。"
        if points_filtered
        else "点击枢纽站名称可进入车站时刻表详情页，点击其他车站可直接定位至实时铁路地图。"
    )
    body = (
        '<section class="hero"><div class="hero-head"><div>'
        f'<h1>{h(name)} <span class="{h(badge_class)}">{h(kind_label)}</span></h1>'
        f'<p class="subtitle">{h(" · ".join(subtitle_parts))}</p>'
        f'</div><a class="cta-button" href="../?line={line_q}">在实时地图中查看本线列车与轨道 →</a></div>'
        '<dl class="facts">'
        f"<div><dt>起讫区间</dt><dd>{h(origin)} — {h(destination)}</dd></div>"
        f"<div><dt>沿线设站</dt><dd>{len(points)} 座车站</dd></div>"
        f"<div><dt>线路里程</dt><dd>{h(length_str)}</dd></div>"
        f"<div><dt>设计时速</dt><dd>{h(speed)}</dd></div>"
        f"<div><dt>线别与电气化</dt><dd>{h(tracks_info)}</dd></div>"
        "</dl></section>\n"
        + sections_card
        + f'<section class="card"><h2>{table_heading}</h2>'
        f'<p class="section-note">{table_note}</p>'
        '<div class="table-wrap"><table><thead>'
        '<tr><th class="num">站序</th><th>车站名称</th><th class="num">里程</th><th>属地 / 地图</th></tr>'
        f"</thead><tbody>{''.join(station_rows_html)}</tbody></table></div>"
        f'<p class="more-link"><a href="../?line={line_q}">在交互式地图上高亮 {h(name)} 全线轨道并查看当前在线列车 →</a></p></section>'
    )

    return render_shell(
        title=title,
        description=description,
        canonical_path=f"/lines/{slug}.html",
        css_href="../directory/seo.css",
        root_prefix="../",
        breadcrumbs=[("中国铁路实况", "../"), ("站线索引", "../directory/"), (name, None)],
        json_ld_nodes=[{
            "@type": "WebPage",
            "name": f"{name}{alias_title}沿线车站与里程表",
            "alternateName": aliases,
            "url": f"{SITE_ORIGIN}/lines/{slug}.html",
            "inLanguage": "zh-CN",
            "isPartOf": {"@id": f"{SITE_ORIGIN}/#website"},
        }],
        body_html=body,
    )


def sample_representative_trains(
    trains: list[dict],
    limit: int = SAMPLE_TRAIN_LIMIT,
    first_days: dict[str, str] | None = None,
) -> tuple[list[dict], int, int]:
    by_number: dict[str, dict] = {}
    for item in trains:
        num = str(item.get("number") or "").strip()
        if not num:
            continue
        existing = by_number.get(num)
        if existing is None or clock_sort_key(item) < clock_sort_key(existing):
            by_number[num] = item
    ordered = sorted(by_number.values(), key=clock_sort_key)
    epochs = first_days or {}
    hsr_count = sum(
        1
        for item in ordered
        if is_hsr_train(str(item.get("number") or ""), epochs.get(str(item.get("id") or ""), ""))
    )
    if len(ordered) <= limit:
        return ordered, len(ordered), hsr_count
    chosen_indices = []
    seen = set()
    for slot in range(limit):
        index = round(slot * (len(ordered) - 1) / (limit - 1))
        if index not in seen:
            seen.add(index)
            chosen_indices.append(index)
    return [ordered[i] for i in chosen_indices], len(ordered), hsr_count


def format_adjacent_links(edge: dict, idx: dict) -> str:
    parts = []
    for side, arrow in (("previous", "←"), ("next", "→")):
        names_seen = set()
        entries = (edge.get("directions") or {}).get(side) or []
        if not entries and edge.get(side):
            entries = [{"name": edge.get(side), "id": edge.get(side + "Id")}]
        links = []
        for entry in entries:
            adj_name = entry.get("name")
            if not adj_name or adj_name in names_seen:
                continue
            names_seen.add(adj_name)
            href, _ = station_href(entry.get("id"), adj_name, idx)
            links.append(f'<a href="{h(href)}">{h(adj_name)}</a>')
        if links:
            parts.append(f'{arrow} {" / ".join(links)}')
    return " · ".join(parts) if parts else "端点站"


def render_station_page(db: sqlite3.Connection, code: str) -> str | None:
    idx = seo_index()
    summary = idx["stations_by_code"].get(code)
    if not summary:
        return None
    details = station_details(db, code)
    if not details:
        return None

    name = details.get("name") or summary["name"]
    station_title = name if name.endswith("站") else f"{name}站"
    pinyin = (details.get("pinyin") or "").strip()
    location = (details.get("location") or "").strip()
    operators = [op for op in (details.get("operators") or []) if op]

    raw_lines = details.get("lines") or []
    dedup_lines = []
    seen_lines = set()
    for edge in raw_lines:
        key = edge.get("eid") or edge.get("line")
        if key and key not in seen_lines:
            seen_lines.add(key)
            dedup_lines.append(edge)

    sampled_trains, unique_count, hsr_count = sample_representative_trains(
        details.get("trains") or [],
        first_days=_cached_trip_first_days(),
    )
    reg_count = max(0, unique_count - hsr_count)

    total_calls = summary.get("total") or len(details.get("trains") or [])
    origins = summary.get("origin") or 0
    through = summary.get("through") or 0
    terminals = summary.get("terminal") or 0

    line_names_preview = "、".join(edge["line"] for edge in dedup_lines[:4] if edge.get("line"))
    title = f"{station_title}列车时刻表、实时到发看板与途经线路（{code}） · {SITE_NAME}"
    description = (
        f"{station_title}（电报码 {code}"
        + (f"，位于{location}" if location else "")
        + f"）共服务 {unique_count} 个图定车次号（收录 {total_calls} 班次：始发 {origins}、途经 {through}、终到 {terminals}）"
        + (f"，接入{line_names_preview}等铁路线" if line_names_preview else "")
        + "。查看代表车次到发时刻表并一键打开车站实时到发大屏。"
    )

    line_rows_html = []
    for edge in dedup_lines:
        line_name = edge.get("line") or "铁路线"
        eid = str(edge.get("eid") or "")
        line_slug = idx["line_slug_by_key"].get(eid) or idx["line_slug_by_key"].get(line_name)
        line_href = f"../lines/{line_slug}.html" if line_slug else f"../?line={q(line_name)}"
        raw_rtype = (edge.get("railType") or "").strip()
        rtype = TYPE_LABELS.get(raw_rtype, raw_rtype or "铁路线")
        line_rows_html.append(
            f'<tr><td class="lead"><a href="{h(line_href)}">{h(line_name)}</a></td>'
            f"<td>{h(rtype)}</td>"
            f"<td>{format_adjacent_links(edge, idx)}</td>"
            f'<td><a href="../?line={h(q(line_name))}">地图</a></td></tr>'
        )

    lines_section = ""
    if line_rows_html:
        lines_section = (
            f'<section class="card"><h2>接入铁路线路与邻站方向（{len(dedup_lines)} 条）</h2>'
            '<p class="section-note">点击干线名称可查看全线车站与里程表，点击相邻车站可继续浏览上下行车站资料。</p>'
            '<div class="table-wrap"><table><thead>'
            "<tr><th>铁路线路</th><th>等级</th><th>相邻车站 / 方向</th><th>地图</th></tr>"
            f"</thead><tbody>{''.join(line_rows_html)}</tbody></table></div></section>\n"
        )

    train_rows_html = []
    for tr in sampled_trains:
        num = str(tr.get("number") or "")
        kind_text = KIND_LABELS.get(tr.get("kind") or "", "停靠")
        train_rows_html.append(
            f'<tr><td class="lead"><a href="../?train={h(q(num))}">{h(num)}</a></td>'
            f'<td>{h(tr.get("origin") or "—")} → {h(tr.get("destination") or "—")}</td>'
            f"<td>{h(kind_text)}</td>"
            f'<td class="num">{h(format_clock(tr.get("arrival")))}</td>'
            f'<td class="num">{h(format_clock(tr.get("departure")))}</td></tr>'
        )

    subtitle_bits = [f"电报码 {code}"]
    if pinyin:
        subtitle_bits.append(pinyin)
    if location:
        subtitle_bits.append(location)
    if operators:
        subtitle_bits.append(" / ".join(operators[:2]))

    st_q = h(q(name))
    body = (
        '<section class="hero"><div class="hero-head"><div>'
        f'<h1>{h(station_title)} <span class="badge">{h(code)}</span></h1>'
        f'<p class="subtitle">{h(" · ".join(subtitle_bits))}</p>'
        f'</div><a class="cta-button" href="../?station={st_q}">在实时地图中打开本站实时到发看板 →</a></div>'
        '<dl class="facts">'
        f"<div><dt>服务独立车次号</dt><dd>{unique_count} 个车次（高铁/动车 {hsr_count} · 普速 {reg_count}）</dd></div>"
        f"<div><dt>图定收录班次</dt><dd>{total_calls} 班次（始发 {origins} · 途经 {through} · 终到 {terminals}）</dd></div>"
        f'<div><dt>接入铁路线</dt><dd>{len(dedup_lines) or summary.get("lines") or 0} 条线路</dd></div>'
        f'<div><dt>所在地区</dt><dd>{h(location or "中国大陆铁路网")}</dd></div>'
        "</dl></section>\n"
        + lines_section
        + f'<section class="card"><h2>{h(station_title)}代表车次时刻摘录（全天时段抽样 {len(sampled_trains)} / {unique_count} 个车次）</h2>'
        '<p class="section-note">点击任意车次号可在全国铁路地图上追踪该列车当前实时位置、推算时速与完整停站时刻表。</p>'
        '<div class="table-wrap"><table><thead>'
        '<tr><th>车次</th><th>运行区间</th><th>性质</th><th class="num">到点</th><th class="num">发点</th></tr>'
        f"</thead><tbody>{''.join(train_rows_html)}</tbody></table></div>"
        f'<p class="more-link"><a href="../?station={st_q}">查看 {h(station_title)} 全部 {unique_count} 个车次实时到发时刻大屏与周边列车动态 →</a></p></section>'
    )

    station_ld: dict = {
        "@type": "TrainStation",
        "name": station_title,
        "identifier": code,
        "alternateName": [x for x in dict.fromkeys([name, pinyin, code]) if x],
        "url": f"{SITE_ORIGIN}/stations/{code}.html",
    }
    if location:
        station_ld["address"] = {
            "@type": "PostalAddress",
            "addressCountry": "CN",
            "addressLocality": location,
        }
    if (
        details.get("coordinateQuality") == "reference"
        and isinstance(details.get("lat"), (int, float))
        and isinstance(details.get("lon"), (int, float))
    ):
        station_ld["geo"] = {
            "@type": "GeoCoordinates",
            "latitude": round(float(details["lat"]), 5),
            "longitude": round(float(details["lon"]), 5),
        }

    return render_shell(
        title=title,
        description=description,
        canonical_path=f"/stations/{code}.html",
        css_href="../directory/seo.css",
        root_prefix="../",
        breadcrumbs=[("中国铁路实况", "../"), ("站线索引", "../directory/"), (station_title, None)],
        json_ld_nodes=[station_ld],
        body_html=body,
    )


def render_sitemap_xml(lastmod: str | None = None) -> str:
    idx = seo_index()
    effective_lastmod = lastmod if lastmod is not None else target_lastmod()
    lastmod_tag = f"<lastmod>{h(effective_lastmod)}</lastmod>" if effective_lastmod else ""

    paths = ["/", "/directory/"]
    paths.extend(f"/lines/{item['slug']}.html" for item in idx["lines"])
    paths.extend(f"/stations/{st['id']}.html" for st in idx["stations"])

    blocks = [f"  <url><loc>{SITE_ORIGIN}{h(path)}</loc>{lastmod_tag}</url>" for path in paths]
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(blocks)
        + "\n</urlset>\n"
    )


def render_dynamic_path(url_path: str) -> tuple[int, str, bytes | str] | None:
    """Resolve dynamic SEO routes for the live HTTP server (`backend/serve.py`)."""
    if url_path == "/directory":
        return (301, "text/plain; charset=utf-8", "/directory/")
    if url_path in ("/directory/", "/directory/index.html"):
        return (200, "text/html; charset=utf-8", render_directory_page().encode("utf-8"))
    if url_path == "/sitemap.xml":
        return (200, "application/xml; charset=utf-8", render_sitemap_xml().encode("utf-8"))
    line_match = re.fullmatch(r"/lines/([a-z0-9-]+)\.html", url_path)
    if line_match:
        with closing(sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            page = render_line_page(db, line_match.group(1))
        if page is None:
            return (404, "text/plain; charset=utf-8", b"Not Found")
        return (200, "text/html; charset=utf-8", page.encode("utf-8"))
    station_match = re.fullmatch(r"/stations/([A-Z0-9]{3})\.html", url_path)
    if station_match:
        with closing(sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            page = render_station_page(db, station_match.group(1))
        if page is None:
            return (404, "text/plain; charset=utf-8", b"Not Found")
        return (200, "text/html; charset=utf-8", page.encode("utf-8"))
    return None


def write_static_pages(site_dir: Path, lastmod: str | None = None) -> dict[str, int]:
    """Materialize all static SEO landing pages and the expanded sitemap into `site_dir`."""
    idx = seo_index()
    directory_dir = site_dir / "directory"
    lines_dir = site_dir / "lines"
    stations_dir = site_dir / "stations"
    directory_dir.mkdir(parents=True, exist_ok=True)
    lines_dir.mkdir(parents=True, exist_ok=True)
    stations_dir.mkdir(parents=True, exist_ok=True)

    total_bytes = 0
    dir_bytes = render_directory_page().encode("utf-8")
    (directory_dir / "index.html").write_bytes(dir_bytes)
    total_bytes += len(dir_bytes)

    with closing(sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for item in idx["lines"]:
            slug = item["slug"]
            html_bytes = render_line_page(db, slug).encode("utf-8")
            (lines_dir / f"{slug}.html").write_bytes(html_bytes)
            total_bytes += len(html_bytes)
        for st in idx["stations"]:
            code = str(st["id"])
            html_bytes = render_station_page(db, code).encode("utf-8")
            (stations_dir / f"{code}.html").write_bytes(html_bytes)
            total_bytes += len(html_bytes)

    sitemap_bytes = render_sitemap_xml(lastmod=lastmod).encode("utf-8")
    (site_dir / "sitemap.xml").write_bytes(sitemap_bytes)
    total_bytes += len(sitemap_bytes)

    url_count = 2 + len(idx["lines"]) + len(idx["stations"])
    return {
        "lines": len(idx["lines"]),
        "stations": len(idx["stations"]),
        "urls": url_count,
        "bytes": total_bytes,
    }
