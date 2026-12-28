"""End-to-end Headless Chrome tests for Real OSM Station Yard Track Allocation
and Conflict-Free Parked Consist Spreading at major Chinese railway hubs."""
import asyncio
import sys

from browser_driver import drive


async def check_hubs(ev, wait):
    try:
        await ev("themeControl.setPreference('dark'); setPanelWindow('closed'); true")

        # 1. Zhengzhou East 11:58 peak (8 simultaneous parked trains -> previously dropped 1 & jammed 3 on 1 mainline!)
        await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (11 * 3600 + 58 * 60) * 1000)")
        await ev("map.jumpTo({center: toMapCoordinates([113.7732, 34.7602]), zoom: 15.6}); true")
        await wait("regionLive.activeTrains().filter(x => x.parked).length >= 8")
        await asyncio.sleep(0.4)

        zzd = await ev("""(() => {
          const parked = regionLive.activeTrains().filter(x => x.parked);
          // Check pairwise lateral+longitudinal overlap across all drawn parked trains!
          let overlaps = 0;
          for (let i = 0; i < parked.length; i++) {
            for (let j = i + 1; j < parked.length; j++) {
              if (parkedTrackConflicts([{coord: parked[i].coord, bearing: parked[i].bearing}], parked[j].coord, parked[j].bearing)) {
                overlaps++;
              }
            }
          }
          return {
            count: parked.length,
            overlaps,
            nums: parked.map(p => p.number),
            stats: stationYardSlots.stats,
          };
        })()""")
        assert zzd['count'] >= 8 and zzd['overlaps'] == 0, zzd
        assert zzd['stats']['cachedYards'] >= 1 and zzd['stats']['stickyCount'] >= 8, zzd

        # Verify sticky stability: advance time 30s (one train stays parked) -> parked consist keeps exact same coordinate!
        before_pos = await ev("""(() => {
          const p = regionLive.activeTrains().find(x => x.parked && x.number === 'T952');
          return p ? {coord: p.coord, bearing: p.bearing} : null;
        })()""")
        assert before_pos is not None
        await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (11 * 3600 + 58 * 60 + 30) * 1000)")
        await asyncio.sleep(0.25)
        after_pos = await ev("""(() => {
          const p = regionLive.activeTrains().find(x => x.parked && x.number === 'T952');
          return p ? {coord: p.coord, bearing: p.bearing} : null;
        })()""")
        assert after_pos is not None
        shift_m = await ev(f"geoDistM({before_pos['coord']}, {after_pos['coord']})")
        assert shift_m < 0.05, (before_pos, after_pos, shift_m)

        # Verify selected-train parity: clicking T952 keeps selected-train on the EXACT same platform track!
        await ev("""(() => {
          const p = regionLive.activeTrains().find(x => x.parked && x.number === 'T952');
          showTrip(p.id, p.day, 'region', false);
        })()""")
        await wait("Boolean(map.getSource('selected-train')) && (map.getSource('selected-train')._data?.features?.length || 0) >= 2")
        sel_shift = await ev(f"""(() => {{
          const feats = map.getSource('selected-train')._data.features;
          const head = feats.find(f => !f.properties.car) || feats[0];
          return geoDistM(head.geometry.coordinates, {after_pos['coord']});
        }})()""")
        assert sel_shift < 1.0, sel_shift
        await ev("clearMapSelection(); true")

        # 2. Shenzhen North 08:58 peak (previously dropped 2 of 4 parked trains -> now ALL 4 placed on distinct tracks!)
        await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (8 * 3600 + 58 * 60) * 1000)")
        await ev("map.jumpTo({center: toMapCoordinates([114.0295, 22.6097]), zoom: 15.6}); true")
        await wait("regionLive.activeTrains().filter(x => x.parked).length >= 4")
        szb = await ev("""(() => {
          const parked = regionLive.activeTrains().filter(x => x.parked);
          let overlaps = 0;
          for (let i = 0; i < parked.length; i++) {
            for (let j = i + 1; j < parked.length; j++) {
              if (parkedTrackConflicts([{coord: parked[i].coord, bearing: parked[i].bearing}], parked[j].coord, parked[j].bearing)) {
                overlaps++;
              }
            }
          }
          return {count: parked.length, overlaps};
        })()""")
        assert szb['count'] >= 4 and szb['overlaps'] == 0, szb

        # 3. Nanjing South 14:25 peak (G878 evacuates through mainline onto platform siding while G7636 passes!)
        await ev("liveTimeline.jump(liveTimeline.midnight('2026-12-28') + (14 * 3600 + 25 * 60) * 1000)")
        await ev("map.jumpTo({center: toMapCoordinates([118.7982, 31.9687]), zoom: 15.6}); true")
        await wait("regionLive.activeTrains().filter(x => x.parked).length >= 3")
        njn = await ev("""(() => {
          const all = regionLive.activeTrains();
          const parked = all.filter(x => x.parked);
          const moving = all.filter(x => !x.parked);
          return {parked: parked.length, moving: moving.length};
        })()""")
        assert njn['parked'] >= 3, njn

        print(f'Station yard real-track parked spreading passed: ZZD={zzd["count"]}, SZB={szb["count"]}, NJN={njn["parked"]}.')
    finally:
        await ev("localStorage.removeItem('rails.theme'); clearMapSelection();")


if __name__ == '__main__':
    base = sys.argv[1]
    asyncio.run(drive(base, check_hubs, viewport=(1440, 900)))
