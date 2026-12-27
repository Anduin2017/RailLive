'use strict';

// Immutable, snapshot-scoped files. Only the small manifest is mutable.
const spaceTime = (() => {
  const cache = new Map(), pending = new Map(), failed = new Map();
  const stats = {received:0, speculative:0, usedPrefetch:0, evictedUnused:0, peakBytes:0, bytes:0, loads:0};
  const imminentPriority=.01;
  const budget = 48 * 1024 * 1024;
  const dayMs = 86400000;
  const beijingOffset = 8 * 3600000;
  const cycleDays = 28;
  const cycleMs = cycleDays * dayMs;
  const previous=new Map(), attempted=new Set();
  let manifest, catalog, boot, base, changed=0, notify, raf=0, plan=[], visible=[];
  let desired=new Set(), nextUpdate=0, latency=250, previousCenter, pan=[0,0], assembled, lastPlan='';
  let outdated=false, nextVersionCheck=0;
  const refresh = () => {
    if (!raf) raf=requestAnimationFrame(()=>{raf=0;notify?.();});
  };
  const formatBeijingDate = ms => new Date(ms + beijingOffset).toISOString().slice(0, 10);
  const parseBeijingMidnight = date => Date.parse(date + 'T00:00:00+08:00');

  function buildHorizonInfo(baseMs, horizonDay) {
    if (horizonDay === null) return null;
    const horizonMs = baseMs + horizonDay * dayMs;
    const windowStartMs = horizonMs - (cycleDays - 1) * dayMs;
    const horizonDate = formatBeijingDate(horizonMs);
    const windowStartDate = formatBeijingDate(windowStartMs);
    return {
      cycleDays,
      cycleMs,
      horizonDay,
      horizonMs,
      windowStartMs,
      horizonDate,
      windowStartDate,
      horizonCompact: horizonDate.replaceAll('-', ''),
      windowStartCompact: windowStartDate.replaceAll('-', ''),
      projectMidnight(ms) {
        if (ms <= horizonMs) return ms;
        return ms - cycleMs * Math.ceil((ms - horizonMs) / cycleMs);
      },
      projectDate(date) {
        if (date <= horizonDate) return date;
        const ms = parseBeijingMidnight(date);
        if (!Number.isFinite(ms) || ms <= horizonMs) return date;
        return formatBeijingDate(ms - cycleMs * Math.ceil((ms - horizonMs) / cycleMs));
      }
    };
  }

  function projectDay(d) {
    if (!catalog || catalog.horizonDay === null || d <= catalog.horizonDay) return d;
    return d - cycleDays * Math.ceil((d - catalog.horizonDay) / cycleDays);
  }

  async function read(url,signal) {
    const res=await fetch(url,{signal});
    if (!res.ok) throw Object.assign(Error(res.status),{status:res.status});
    const blob=await res.blob();
    // Some CDNs mark stored .gz files as Content-Encoding: gzip, in which
    // case fetch has already decoded the payload. Geometry is binary in both cases.
    const magic=new Uint8Array(await blob.slice(0,2).arrayBuffer());
    const decoded=new Response(magic[0]===31 && magic[1]===139
      ? blob.stream().pipeThrough(new DecompressionStream('gzip')) : blob);
    if(url.includes('/g/')) {
      const words=new Int32Array(await decoded.arrayBuffer());
      const blocks=new Map();
      for(let i=1+2*words[0];i<words.length;) {
        blocks.set(words[i],i+2);
        i+=2+words[i+1];
      }
      return {data:{words,blocks},wire:blob.size,size:words.byteLength+blocks.size*48};
    }
    const text=await decoded.text();
    return {data:JSON.parse(text),wire:blob.size,size:text.length*3};
  }
  function init() {
    if (!boot) boot=(async()=>{
      const r=await fetch('./space-time/manifest.json',{cache:'no-cache'});
      if (!r.ok) throw Error(r.status);
      manifest=await r.json();
      base='./space-time/'+manifest.version+'/';
      catalog=(await read(base+'catalog.gz')).data;
      catalog.base=parseBeijingMidnight(catalog.base);
      catalog.days=new Set();
      catalog.geo=new Set(catalog.homes);
      const serviceWeight=new Map();
      for (const [,service] of Object.values(catalog.runs)) {
        const key=String(service);
        serviceWeight.set(key,(serviceWeight.get(key)||0)+1);
      }
      const dailyRuns=new Map();
      let minDay=Infinity, peakRuns=0;
      for (const [service,days] of Object.entries(catalog.services)) {
        const weight=serviceWeight.get(service)||1;
        catalog.services[service]=new Set(days);
        for(const d of days) {
          catalog.days.add(d);
          if (d<minDay) minDay=d;
          const total=(dailyRuns.get(d)||0)+weight;
          dailyRuns.set(d,total);
          if (total>peakRuns) peakRuns=total;
        }
      }
      let horizonDay=-Infinity;
      for (const [d,total] of dailyRuns) {
        if (total>=peakRuns*0.5 && d>horizonDay) horizonDay=d;
      }
      catalog.horizonDay=Number.isFinite(horizonDay) && horizonDay-minDay>=cycleDays-1 ? horizonDay : null;
      catalog.horizonInfo=buildHorizonInfo(catalog.base,catalog.horizonDay);
      refresh();
      if (typeof liveTimeline!=='undefined') liveTimeline.refreshCalendar?.();
    })().catch(()=>{setTimeout(()=>{boot=null;init();},2000)});
    return boot;
  }
  async function checkVersion() {
    if (outdated || performance.now()<nextVersionCheck) return;
    nextVersionCheck=performance.now()+30000;
    try {
      const response=await fetch('./space-time/manifest.json',{cache:'no-cache'});
      if (response.ok) {
        const latest=await response.json();
        if (latest.version && latest.version!==manifest.version) {
          // Other open panels also pin records from this snapshot.
          outdated=true;
          refresh();
        }
      }
    } catch { /* Keep retrying the current tile on transient network failures. */ }
  }
  function touch(key,used) {
    const v=cache.get(key);
    if (v) {
      cache.delete(key);cache.set(key,v);
      if (used && v.prefetch) {v.prefetch=false;stats.usedPrefetch+=v.wire;}
    }
    return v;
  }
  function trim() {
    if (stats.bytes<=budget) return;
    for (const [key,v] of cache) {
      if (desired.has(key)) continue;
      if (v.prefetch) stats.evictedUnused+=v.wire;
      stats.bytes-=v.size;cache.delete(key);
      if (stats.bytes<=budget) break;
    }
  }
  function pump() {
    if (outdated) return;
    const now=performance.now();
    for (const job of plan) {
      if(pending.size>=(job.priority<=imminentPriority?48:6)) break;
      const {key,priority}=job;
      if(priority>0 && attempted.has(key))continue;
      if(cache.has(key)||pending.has(key)||(failed.get(key)||0)>now) continue;
      const controller=new AbortController();
      pending.set(key,controller);
      read(base+key+'.gz',controller.signal).then(v=>{
        if(controller.signal.aborted) return;
        const elapsed=performance.now()-now;
        latency=.85*latency+.15*elapsed;
        v.prefetch=priority>0;
        if(v.prefetch)attempted.add(key);
        stats.received+=v.wire;stats.loads++;
        if(v.prefetch) stats.speculative+=v.wire;
        if(!key.startsWith('g/')) {
          const deps=new Set();
          for(const row of v.data) {
            const refs=row[0]===0 ? row[4] : row[0]===1 ? row[8] : row[6]?.[1];
            if(refs)for(const [id] of refs)deps.add(catalog.homes[id]);
          }
          v.deps=[...deps];
          nextUpdate=0;
          refresh();
        }
        cache.set(key,v);stats.bytes+=v.size;trim();
        stats.peakBytes=Math.max(stats.peakBytes,stats.bytes);
        if(desired.has(key)) {changed++;refresh();}
        failed.delete(key);
      }).catch(error=>{
        if (!controller.signal.aborted) {
          if (error.status===404 || error.status===410) void checkVersion();
          failed.set(key,performance.now()+2000);setTimeout(refresh,2050);
        }
      }).finally(()=>{
        if(pending.get(key)===controller)pending.delete(key);
        pump();
      });
    }
  }
  function slotKey(cell,bucket) {
    const slot=((bucket%288)+288)%288, bits=catalog.cells[cell];
    if(!bits || !(parseInt(bits.slice(2*(slot>>3),2*(slot>>3)+2),16)&(1<<(slot%8))))return null;
    return cell+'/'+slot;
  }
  function schedule(time,b,rate) {
    // Bucket zero is midnight Beijing time. Distances outside the visible
    // rectangle are measured in grid cells; time is measured in five-minute slices.
    const span=manifest.step, W=300000, local=time+28800000;
    const bucket=Math.floor(local/W), phase=local/W-bucket;
    const box=b.map(x=>Math.floor(x/span));
    const cx=(b[0]+b[2])/(2*span), cy=(b[1]+b[3])/(2*span);
    if(previousCenter) {
      const dx=cx-previousCenter[0],dy=cy-previousCenter[1];
      if(Math.abs(dx)+Math.abs(dy)>.01)pan=[Math.sign(dx),Math.sign(dy)];
    }
    previousCenter=[cx,cy];
    const forward=rate>=0, remaining=(forward?1-phase:phase)*W;
    const lead=Math.abs(rate)*Math.max(1500,latency*4);
    const horizon=W+Math.abs(rate)*Math.max(15000,latency*4);
    const depth=Math.min(4,Math.floor(horizon/W));
    const urgent=rate!==0 && remaining<=lead;
    const stamp=[...box,bucket,Math.sign(rate),depth,urgent,...pan].join('/');
    if(stamp===lastPlan && performance.now()<nextUpdate) return;
    if(stamp!==lastPlan)attempted.clear();
    lastPlan=stamp;nextUpdate=performance.now()+800;
    const jobs=new Map(), current=[];
    desired=new Set();
    function add(key,priority) {
      if(priority===0)desired.add(key);
      if(!jobs.has(key)||jobs.get(key)>priority)jobs.set(key,priority);
    }
    for(let x=box[0]-2;x<=box[2]+2;x++) for(let y=box[1]-2;y<=box[3]+2;y++){
      const cell=x+'_'+y;
      if(!catalog.cells[cell])continue;
      const dx=x-Math.max(box[0],Math.min(box[2],x)),dy=y-Math.max(box[1],Math.min(box[3],y));
      const spatial=Math.hypot(dx/(dx*pan[0]>0?2:1.3),dy/(dy*pan[1]>0?2:1.3));
      for(let dt=-depth;dt<=depth;dt++){
        const ahead=forward?dt:-dt;
        const temporal=ahead>=0?ahead/depth:-ahead;
        if(spatial*spatial+temporal*temporal>1.001)continue;
        const key=slotKey(cell,bucket+dt);
        if(!key)continue;
        const priority=!spatial&&!dt?0:!spatial&&ahead===1&&urgent?imminentPriority:.1+spatial+temporal;
        add(key,priority);
        const deps=cache.get(key)?.deps;
        if(deps)for(const home of deps)add('g/'+home,priority);
        else if(catalog.geo.has(x*1024+y))add('g/'+(x*1024+y),priority);
        if(priority===0)current.push([cell,key]);
      }
    }
    visible=current;
    plan=Array.from(jobs,([key,priority])=>{
      const [x,y]=key.startsWith('g/')
        ? [Math.floor(Number(key.slice(2))/1024),Number(key.slice(2))%1024]
        : key.split('/')[0].split('_').map(Number);
      return {key,priority,distance:Math.hypot(x+.5-cx,y+.5-cy)};
    }).sort((p,q)=>p.priority-q.priority || p.distance-q.distance);
    for(const [key,c] of pending)if(!jobs.has(key))c.abort();
    trim();pump();
  }
  function pathOf(refs,packs) {
    const pieces=[];
    let current=null, prevX=0, prevY=0, prevD=0;
    for(const [key,offset] of refs) {
      const {words,blocks}=packs.get(catalog.homes[key]);
      const start=blocks.get(key), end=start+words[start-1];
      if (end-start<4) continue;
      const firstVertex=1+2*words[start];
      const firstX=words[firstVertex], firstY=words[firstVertex+1];
      const firstD=offset+words[start+1]/100;
      let continuous=Boolean(current) && firstX===prevX && firstY===prevY && Math.abs(firstD-prevD)<=0.05;
      if (continuous && current.length>=2) {
        // Also split zero-gap station reversals (>104 deg U-turn at a shared vertex).
        const lon0=firstX/1e7, lat0=firstY/1e7;
        let inPt=null;
        for (let k=current.length-2; k>=0; k--) {
          if (current[k][1]!==lon0 || current[k][2]!==lat0) { inPt=current[k]; break; }
        }
        let outX=firstX, outY=firstY, hasOut=false;
        for (let k=start+2; k<end; k+=2) {
          const v=1+2*words[k];
          if (words[v]!==firstX || words[v+1]!==firstY) { outX=words[v]; outY=words[v+1]; hasOut=true; break; }
        }
        if (inPt && hasOut) {
          const cosLat=Math.max(0.15,Math.cos(lat0*Math.PI/180));
          const ix=(lon0-inPt[1])*cosLat, iy=lat0-inPt[2];
          const ox=((outX-firstX)/1e7)*cosLat, oy=(outY-firstY)/1e7;
          const il=Math.hypot(ix,iy), ol=Math.hypot(ox,oy);
          if (il>1e-10 && ol>1e-10 && (ix*ox+iy*oy)/(il*ol)<-0.25) continuous=false;
        }
      }
      if (!continuous) {
        current=[];
        pieces.push(current);
      }
      for(let i=start+(continuous?2:0);i<end;i+=2) {
        const vertex=1+2*words[i];
        const vx=words[vertex], vy=words[vertex+1], vd=offset+words[i+1]/100;
        current.push([vd,vx/1e7,vy/1e7]);
        prevX=vx; prevY=vy; prevD=vd;
      }
    }
    return pieces;
  }
  function windowAt(time,b,rate,callback) {
    notify=callback;
    if(!catalog){init();return null;}
    schedule(time,b,rate);
    const day=Math.floor((time-catalog.base)/dayMs);
    const tag=[lastPlan,changed,day].join('|');
    if(assembled?.key===tag && assembled.complete)return assembled;
    const seen=new Set(), dates=new Map(), runs=[],display=[],stationCalls=[];
    const bucket=Math.floor(time/300000), onScreen=new Set();
    const current=[], waiting=[];
    for(const [cell,key] of visible) {
      const tile=touch(key,true);
      if(tile && tile.deps.every(home=>cache.has('g/'+home)))current.push([cell,tile,false]);
      else waiting.push([cell,tile,true]);
    }
    const ready=current.length;
    for(const [cell,tile,fallback] of current.concat(waiting)) {
      onScreen.add(cell);
      let record=previous.get(cell);
      if(fallback) {
        if(!record || Math.abs(record.bucket-bucket)>1)continue;
      } else {
        if(record?.bucket!==bucket || record.tile!==tile) {
          const packs=new Map(tile.deps.map(home=>[home,touch('g/'+home,true).data]));
          record={tile,packs,bucket,day,paths:new Map()};
          previous.set(cell,record);
        }
      }
      for(const row of record.tile.data) {
        const [type,id,offset]=row, [number,service,start,end,destination,numberChanges]=catalog.runs[id];
        const serviceDay=record.day-offset;
        const effectiveDay=projectDay(serviceDay);
        if(!catalog.services[service].has(effectiveDay))continue;
        const instance=[type,id,serviceDay,type?row[3]:''].join('/');
        if(seen.has(instance))continue;
        const midnight=catalog.base+serviceDay*dayMs;
        if(!dates.has(serviceDay))dates.set(serviceDay,liveTimeline.iso(midnight).slice(0,10));
        const run={id,number,midnight,day:dates.get(serviceDay),start,end,destination,
          ...(numberChanges ? {numberChanges} : {})};
        const sec=(time-midnight)/1000;
        let pieces=record.paths.get(row);
        const refs=type===0 ? row[4] : type===1 ? row[8] : row[6]?.[1];
        if(refs && !pieces) {
          pieces=pathOf(refs,record.packs);
          record.paths.set(row,pieces);
        }
        if(type===0) {
          if (!pieces?.length) continue;
          if(fallback) {
            const at=peerDistance(row[3],sec);
            if(at==null || at<pieces[0][0][0] || at>pieces.at(-1).at(-1)[0])continue;
          }
          const flags=row[8]||0;
          runs.push({...run,curve:row[3],pieces,departures:row[5],arrivals:row[6],stops:row[7],
            directedTrack:Boolean(flags&1),osmRouted:Boolean(flags&2)});
        } else if(type===1) {
          if (!pieces?.length) continue;
          const flags=row[10]||0;
          const leg={...run,seq:row[3],start:row[4],end:row[5],kind:row[6],length:row[7],pieces,next:row[9],
            directedTrack:Boolean(flags&1),osmRouted:Boolean(flags&2)};
          if(fallback) {
            const pose=displayMotion(leg,sec);
            if(!pose || pose.at<pieces[0][0][0] || pose.at>pieces.at(-1).at(-1)[0])continue;
          }
          display.push(leg);
        } else {
          const pose=row[6];
          const flags=pose?.[2]||0;
          stationCalls.push({...run,origin:row[3]===0,terminal:row[5]==='terminal',stop:row[4],
            pose:pose && pieces?.length ? {at:pose[0],pieces,directedTrack:Boolean(flags&1),osmRouted:Boolean(flags&2)} : null});
        }
        seen.add(instance);
      }
    }
    for(const cell of previous.keys())if(!onScreen.has(cell))previous.delete(cell);
    stats.complete=ready===visible.length;
    stats.visible=visible.length;
    stats.peakPreparedPoints=Math.max(stats.peakPreparedPoints||0,[...runs,...display].reduce((n,r)=>n+r.pieces.reduce((m,p)=>m+p.length,0),0));
    if(!ready && visible.length && !runs.length && !display.length && !stationCalls.length)return null;
    const modeled=new Set(runs.map(r=>r.id+'/'+r.day));
    const effectiveViewDay=projectDay(day);
    const extended=catalog.horizonDay!==null && day>catalog.horizonDay;
    assembled={key:tag,runs,display,stationCalls:stationCalls.filter(r=>r.origin||r.terminal||!modeled.has(r.id+'/'+r.day)),
      covered:catalog.days.has(effectiveViewDay)||runs.length||display.length||stationCalls.length,
      extended,
      complete:ready===visible.length};
    return assembled;
  }
  async function loadSpotRange({lon, lat, radiusM = 150, dateStr, startSec = 0, endSec = 86400, signal, onChunk}) {
    if (!catalog) await init();
    if (!catalog || !manifest) throw Error('时空索引尚未就绪');
    const dayMidnight = parseBeijingMidnight(dateStr);
    if (!Number.isFinite(dayMidnight)) throw Error('无效日期');
    const dayIdx = Math.floor((dayMidnight - catalog.base) / dayMs);
    const span = manifest.step;
    const dLat = radiusM / 111320;
    const dLon = dLat / Math.max(0.15, Math.cos(lat * Math.PI / 180));
    const x0 = Math.floor((lon - dLon) / span), x1 = Math.floor((lon + dLon) / span);
    const y0 = Math.floor((lat - dLat) / span), y1 = Math.floor((lat + dLat) / span);
    const s0 = Math.max(0, Math.floor(startSec / 300));
    const s1 = Math.min(287, Math.floor(Math.max(startSec, endSec - 1) / 300));
    const queue = [];
    for (let cx = x0; cx <= x1; cx++) {
      for (let cy = y0; cy <= y1; cy++) {
        const cell = cx + '_' + cy;
        if (!catalog.cells[cell]) continue;
        for (let slot = s0; slot <= s1; slot++) {
          const key = slotKey(cell, slot);
          if (key) queue.push({slot, key});
        }
      }
    }
    const totalSlots = queue.length;
    const packMemo = new Map();
    const packPending = new Map();
    async function loadPack(home) {
      if (packMemo.has(home)) return packMemo.get(home);
      const cachedPack = touch('g/' + home, true);
      if (cachedPack?.data) {
        packMemo.set(home, cachedPack.data);
        return cachedPack.data;
      }
      if (!packPending.has(home)) {
        const p = read(base + 'g/' + home + '.gz', signal).then(v => {
          packMemo.set(home, v.data);
          if (!cache.has('g/' + home)) {
            cache.set('g/' + home, v);
            stats.bytes += v.size;
            trim();
          }
          return v.data;
        }).finally(() => packPending.delete(home));
        packPending.set(home, p);
      }
      return packPending.get(home);
    }
    let cursor = 0, done = 0;
    const dateMemo = new Map();
    async function worker() {
      while (cursor < queue.length) {
        if (signal?.aborted) return;
        const job = queue[cursor++];
        const cachedTile = touch(job.key, false);
        const rows = cachedTile?.data || (await read(base + job.key + '.gz', signal)).data;
        if (signal?.aborted) return;
        const activeRows = [];
        const homesNeeded = new Set();
        for (const row of rows) {
          const rowType = row[0];
          if (rowType !== 0 && rowType !== 1) continue;
          const runId = row[1], offset = row[2];
          const meta = catalog.runs[runId];
          if (!meta) continue;
          const serviceDay = dayIdx - offset;
          const effectiveDay = projectDay(serviceDay);
          if (!catalog.services[meta[1]].has(effectiveDay)) continue;
          const refs = rowType === 0 ? row[4] : row[8];
          if (!refs?.length) continue;
          for (const [blockId] of refs) homesNeeded.add(catalog.homes[blockId]);
          activeRows.push({rowType, runId, meta, serviceDay, row, refs});
        }
        const entries = [];
        if (activeRows.length) {
          const packs = new Map();
          await Promise.all([...homesNeeded].map(async home => {
            packs.set(home, await loadPack(home));
          }));
          if (signal?.aborted) return;
          for (const item of activeRows) {
            const pieces = pathOf(item.refs, packs);
            if (!pieces.length) continue;
            const midnight = catalog.base + item.serviceDay * dayMs;
            let serviceDate = dateMemo.get(item.serviceDay);
            if (!serviceDate) {
              serviceDate = formatBeijingDate(midnight);
              dateMemo.set(item.serviceDay, serviceDate);
            }
            entries.push({
              rowType: item.rowType,
              id: item.runId,
              number: item.meta[0],
              numberChanges: item.meta[5] || null,
              destination: item.meta[4],
              serviceDate,
              midnight,
              slot: job.slot,
              row: item.row,
              pieces
            });
          }
        }
        done++;
        if (onChunk) onChunk({done, total: totalSlots, entries});
      }
    }
    const workers = Array.from({length: Math.min(10, Math.max(1, totalSlots))}, () => worker());
    await Promise.all(workers);
    return {
      dayMidnight,
      totalSlots,
      extended: catalog.horizonDay !== null && dayIdx > catalog.horizonDay,
      covered: catalog.days.has(projectDay(dayIdx))
    };
  }
  function reset() {
    for(const c of pending.values())c.abort();
    desired.clear();attempted.clear();previous.clear();visible=[];plan=[];assembled=null;lastPlan='';previousCenter=null;pan=[0,0];trim();
  }
  // Fetch version and calendar while the base map initializes.
  init();
  return {windowAt,loadSpotRange,reset,stats,horizon(){return catalog?.horizonInfo || null;},get outdated(){return outdated;}};
})();
