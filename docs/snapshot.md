# 快照维护

现行快照基于 2026-12-29 时刻表发行版（2026-12-28 新运行图）与 2026-12-29 OpenStreetMap 铁路路网提取包。维护前，在仓库根目录运行 `python3 tools/prepare.py`，然后进入 `build/app/` 执行生成命令。这里的 `data/`、`map/` 和 `space-time/` 都指向所选快照。更新时使用独立的可写工作快照并保留原始输入，验证通过后再部署。

## 构建输入

运行包用于部署。完整重建还会用到运行包之外的输入，请保存在自己的工作快照中。

| 目录 | 需要保留的输入 |
| --- | --- |
| `data/` | 上游发行版的 `output_gtfs.zip`、`lines.json`、发行信息、许可、同版本坐标参考，以及本地带出处的 `line-facts.json` 与 `osm-rail.json` |
| `data/cnrail-source/` | 已采集的站卡、线路详情和发现记录，供导入、建图、审计使用 |
| `map/` | 原始 `tilejson.json`、`style.json`、已改成本地资源地址的 `offline-style.json`、补充点位、轨道细节及覆盖信息 |

## 数据覆盖

- 地理背景底图衍生自[中国铁路地图](https://cnrail.geogv.org/zhcn/)的矢量瓦片（[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)），离线范围为东经 69°–136°、北纬 17°–56°（缩放 1–8 级，继续放大时复用第 8 级）。构建时会剥离原铁路与站点图层，改由 OpenStreetMap（ODbL）自编译全国 `z=1..12` 离线铁路瓦片（`map/osm-rail/`，含复线、股道、站台、桥隧与地铁）及统一车站图标层，前端缩放上限支持至 `z=17`。中文地图文字使用设备上已安装的中文字体。
- 基础时刻表来自 [Chinese Railway GTFS 2026-12-29](https://github.com/wensimehrp/chinese-railway-gtfs/releases/tag/gtfs-20261229-095553)（并结合 [2026-12-20 供体轨迹发行版](https://github.com/wensimehrp/chinese-railway-gtfs/releases/tag/gtfs-20261220-065539)），该版覆盖 **2026-12-28 至 2027-03-20**，含 **13,967 趟客运班次、3,333 座客运时刻表车站**；全网车次已统一采用 2026-12-28 新运行图车次前缀（动车组 `G/T/K/D/C`、市域 `S`、普速 `Z/N/V`），既往 2026-11 普速补充包已退役。缺少实测轨迹的区间与新开通线路会结合区域索引及 OpenStreetMap 铁路拓扑自动补配。大于 24 小时的 GTFS 时刻显示为次日或之后，如 03:10 (+1)。
- 地图叠加层用 2,570 个同名车站拟合坐标转换，使 GTFS 路线与原站瓦片对齐。底图与时刻表来自不同快照，个别站点仍可能有位置误差。
- 搜索完整车次号直接查看时刻和线路。也可搜车次前缀、车站名或线路名，点击地图车站和所选线路的停站点查看信息。
- 车站详情分为概览、列车和统计。概览按原站站卡的 kid 读取接入线路，每行保留线路 eid、简称、颜色、邻站及方向，点击直接进入该 eid 的详情。源站站卡与 GTFS 优先以电报码和站名关联。缺少电报码时，仅在两侧站名均唯一且校正后点位相距不超过 200 米时补充关联。缺少原站关系时，界面会标明 GTFS 配套线路表来源。列车列表显示运行区间、本站到达和离开时间，可按始发、经停和终到筛选。时刻以本地快照为准。
- 车站统计展示始发站和终到站排行、24 小时到发量、停靠类型占比、起终点组合和经停车停留时长。点击图表项可查看相应列车。统计单位是快照中的停靠记录，一趟车在本站的一次停靠算一条。筛选线路时，可按进站、离站或任一侧统计。线路归属用列车轨迹与本地瓦片匹配，或用只属于一条候选线路的相邻站判断。线路证据不足或冲突的记录显示为待确认，不纳入所选线路图表。
- 点地图上的线路名称或车站详情中的接入线路，可以高亮轨道并按站序编号。GTFS 发行包附带的线路表收录 759 条线路的客观站名、电报码与里程信息（GTFS 自身的 `route_id` 在本发行版中是车次号）。站卡与线路元数据保存在本地工作快照的 `data/cnrail-source/`，服务读取打包后的 `data/cnrail-graph.json.gz`；线路归档 `data/cnrail-lines.json` 作为补充来源，提供铁路类型、线路总数、电气化、设计时速和原站站序，以源数据实际收录的字段为准。两份站序有差异时可以切换。另行核实的线路类型、设计时速、全线长度及出处保存在 `data/line-facts.json`。原站关系优先展示对应 eid 的技术分类。GTFS 补充记录仅使用已核实资料或已通过站序核验的原站类型；线路名明确写有“联络线”时也可按联络线筛选，技术类型缺失时以此显示其用途；其余缺失类型显示为未知。底图多段共用一个名称时提供按 ID 区分的候选线路。
- 底图保留 OpenStreetMap contributors 和中国铁路地图的署名。基础 GTFS 由 wensimehrp（Jeremy Gao）发布，采用 CC BY 4.0。原始 GTFS、发行信息和许可保存在 `data/`，容器通过只读挂载访问运行快照。

## 维护

- `python3 import_gtfs.py` 从 `data/output_gtfs.zip` 和 `data/lines.json` 重建 SQLite 索引。
- 更新本地离线底图输入后，运行 `python3 build_basemap_tiles.py` 生成地理背景 `scenery` 瓦片，运行 `python3 build_osm_rail_tiles.py` 编译全国 `z=1..12` OSM 轨道瓦片。
- `python3 index_rail_map.py` 从本地离线瓦片重建线路视野和站点位置索引。`map/rail-extra-points.json` 保存补充坐标。京沪高速线底图缺失的末段以快照中的 G25 运行径路补齐。京哈高速线全线详情按事实文件里的区段配置读取京沈段和沈哈段站序，保留各段里程。

### 站线资料重建与对账

1. 准备好本地独立管理的原始输入快照后，运行 `python3 import_gtfs.py` 核验时刻表中的候选站码别名，随后运行 `python3 build_cnrail.py` 生成 `data/cnrail-graph.json.gz`。保留各来源的独立站序，比较 GTFS 与原站的完整站序以识别异名。底图同名或别名候选需要再用轨道附近的站点坐标验证，匹配证据随快照打包。
2. 运行 `python3 audit_cnrail.py`。逐行核验站线关系与本地详情、GTFS 原始停靠时刻和车站合并结果，输出 `data/cnrail-audit.json`。运行中的服务也提供 [离线对账报告](http://127.0.0.1:8080/api/source/coverage)。其中分别列出缺失详情、未匹配实体、底图待核轨道以及记录之间的差异。先在候选容器验证，再替换本地服务。

例如深圳站的原站站卡列出广深线，原站京九线详情止于常平；GTFS 配套京九线站序另含深圳东、深圳、九龙。原站站卡打开其线路 ID，线路详情提供独立的 GTFS 站序对照。

GTFS 站点使用 WGS84。构建时逐站比对同一发行标签的 `coordinates.csv`；上游对缺失的站名会用相邻站点插值。插值、同名多点和坐标不一致的记录不参与几何匹配。能以原站 ID 定位时，站卡和列车标记优先采用该点位。坐标参考可用 `python3 gtfs_coordinates.py` 更新，二次发现阶段也会按本地发行标签校验。参见[该版本生成器](https://github.com/wensimehrp/chinese-railway-gtfs/blob/gtfs-20261229-095553/gen_gtfs.py)。

### 更新运动模型和时空片

在完成时刻表、底图和原站资料对账后，按依赖顺序生成以下产物。生成运动曲线需要 Node.js。全国重算时请预留旧版与候选版本同时占用的空间。

```sh
python3 build_relations.py
python3 region_live.py
python3 osm_route_tracks.py
python3 station_symbols.py
python3 space_tiles.py
python3 audit_live.py
```

生成器会把运行片按地理网格和五分钟时间窗写入版本目录。客户端先读取 `space-time/manifest.json`，再获取对应版本的几何、开行日历和运行片。如果分发到静态文件服务，应先放好版本目录，再切换清单。`.gz` 文件按原始字节提供，浏览器负责解压。

从仓库根目录验收当前快照：

```sh
python3 -m unittest discover -s tests/snapshot -p 'test_*.py'
python3 tests/snapshot/verify_space_tiles.py
```

回归覆盖跨日班次、同线车序、路径补配与到发时刻。全量对账会解压运行片和几何块，请预留数分钟。扫描结果写入快照的 `data/live-audit/` 目录，包含 JSON 摘要和 CSV 明细。完整运行快照的导出方式见 [README](../README.md)。
