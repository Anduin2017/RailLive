'use strict';

function peerDistance(samples, t) {
  if (!samples?.length || t<samples[0][0] || t>samples.at(-1)[0]) return null;
  let lo=0, hi=samples.length-1;
  while (lo<hi) {
    const mid=(lo+hi+1)>>>1;
    if (samples[mid][0]<=t) lo=mid;
    else hi=mid-1;
  }
  const [time,at]=samples[lo];
  if (t===time) return at;
  const next=samples[lo+1];
  if (at===null || !next || next[1]===null) return null;
  return at+(next[1]-at)*(t-time)/(next[0]-time);
}

// Geometry distances use the unshifted GTFS coordinates; apply the basemap
// transform only when drawing. All internal motion quantities use metres and seconds.
function motionPath(points, trackSpans = null, inferredLegs = null) {
  const metres = Math.PI * 6371008.8 / 180;
  const segments = [];
  const pieces = [];
  const distances = Array.from({length: points.length}, () => 0);
  let length = 0;

  const isReversal = (prevPiece, i0, i1) => {
    if (!prevPiece || prevPiece.length < 2) return false;
    const [lon0, lat0] = points[i0];
    let inPt = null;
    for (let k = prevPiece.length - 2; k >= 0; k--) {
      if (prevPiece[k][1] !== lon0 || prevPiece[k][2] !== lat0) { inPt = prevPiece[k]; break; }
    }
    let outPt = null;
    for (let k = i0 + 1; k <= i1; k++) {
      if (points[k][0] !== lon0 || points[k][1] !== lat0) { outPt = points[k]; break; }
    }
    if (!inPt || !outPt) return false;
    const cosLat = Math.max(0.15, Math.cos(lat0 * Math.PI / 180));
    const ix = (lon0 - inPt[1]) * cosLat, iy = lat0 - inPt[2];
    const ox = (outPt[0] - lon0) * cosLat, oy = outPt[1] - lat0;
    const il = Math.hypot(ix, iy), ol = Math.hypot(ox, oy);
    return il > 1e-10 && ol > 1e-10 && (ix * ox + iy * oy) / (il * ol) < -0.25;
  };

  const pushSpanSegments = (indexSpans) => {
    let currentPiece = null;
    let prevI1 = -1;
    let prevD1 = NaN;
    for (const [raw0, raw1] of indexSpans) {
      const i0 = Math.max(0, raw0), i1 = Math.min(points.length - 1, raw1);
      if (i1 <= i0) continue;
      const continuous = Boolean(currentPiece) && i0 === prevI1
        && Math.abs(distances[i0] - prevD1) <= 0.05
        && !isReversal(currentPiece, i0, i1);
      if (!continuous) {
        currentPiece = [[distances[i0], points[i0][0], points[i0][1]]];
        pieces.push(currentPiece);
      }
      for (let i = i0 + 1; i <= i1; i++) {
        const start = distances[i - 1], end = distances[i];
        currentPiece.push([end, points[i][0], points[i][1]]);
        if (!(end > start)) continue;
        const [x, y] = points[i - 1], [u, v] = points[i];
        const scale = metres * Math.cos((y + v) * Math.PI / 360);
        const dx = (u - x) * scale, dy = (v - y) * metres;
        const size = Math.hypot(dx, dy);
        if (!size) continue;
        segments.push({x, y, u, v, scale, dx, dy, size, start, end});
      }
      prevI1 = i1;
      prevD1 = distances[i1];
    }
  };

  if (trackSpans?.length) {
    const raw = Array.from({length: points.length}, () => 0);
    for (let i = 1; i < points.length; i++) {
      const [x, y] = points[i - 1], [u, v] = points[i];
      raw[i] = raw[i - 1] + metres * Math.hypot((u - x) * Math.cos((y + v) * Math.PI / 360), v - y);
    }
    const assigned = new Uint8Array(points.length);
    const validSpans = [];
    for (const [i0, i1, d0, d1] of trackSpans) {
      if (i1 <= i0) continue;
      const r0 = raw[i0], rSpan = raw[i1] - r0, dSpan = d1 - d0;
      for (let i = i0; i <= i1; i++) {
        const f = rSpan > 1e-9 ? (raw[i] - r0) / rSpan : (i - i0) / (i1 - i0);
        distances[i] = d0 + f * dSpan;
        assigned[i] = 1;
      }
      validSpans.push([i0, i1]);
    }
    for (let i = 1; i < points.length; i++) {
      if (!assigned[i]) distances[i] = distances[i - 1] + (raw[i] - raw[i - 1]);
    }
    pushSpanSegments(validSpans);
    length = distances.length ? distances[distances.length - 1] : 0;
  } else {
    for (let i = 1; i < points.length; i++) {
      const [x, y] = points[i - 1], [u, v] = points[i];
      const scale = metres * Math.cos((y + v) * Math.PI / 360);
      const size = Math.hypot((u - x) * scale, (v - y) * metres);
      length += size;
      distances[i] = length;
    }
    const validSpans = inferredLegs?.length
      ? inferredLegs.filter(leg => leg && leg[1] > leg[0])
      : points.length >= 2 ? [[0, points.length - 1]] : [];
    pushSpanSegments(validSpans);
  }
  function project(lon, lat, after = -1) {
    let best = null, gap = 1200;
    for (const s of segments) {
      if (s.end <= after || lat < Math.min(s.y,s.v)-0.012 || lat > Math.max(s.y,s.v)+0.012 ||
          lon < Math.min(s.x,s.u)-0.025 || lon > Math.max(s.x,s.u)+0.025) continue;
      const x = (lon-s.x)*s.scale, y = (lat-s.y)*metres;
      const f = Math.max(0, Math.min(1,(x*s.dx+y*s.dy)/(s.size*s.size)));
      const at = s.start + f*(s.end-s.start), error = Math.hypot(x-f*s.dx,y-f*s.dy);
      if (at > after && error < gap) { best = at; gap = error; }
    }
    return best;
  }
  function point(at) {
    let lo=0, hi=segments.length-1;
    while (lo<hi) {
      const mid=(lo+hi)>>>1;
      if (segments[mid].end < at) lo=mid+1;
      else hi=mid;
    }
    const s=segments[lo], span=s.end-s.start || 1;
    const f=Math.max(0,Math.min(1,(at-s.start)/span));
    return [s.x+(s.u-s.x)*f,s.y+(s.v-s.y)*f];
  }
  function pointExtended(at) {
    if (!segments.length) return [0,0];
    if (at < 0) {
      const s=segments[0], f=(at-s.start)/(s.end-s.start || 1);
      return [s.x+(s.u-s.x)*f,s.y+(s.v-s.y)*f];
    }
    if (at > length) {
      const s=segments[segments.length-1], f=(at-s.start)/(s.end-s.start || 1);
      return [s.x+(s.u-s.x)*f,s.y+(s.v-s.y)*f];
    }
    return point(at);
  }
  function piecePoint(piece, at) {
    let lo = 0, hi = piece.length - 1;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >>> 1;
      if (piece[mid][0] <= at) lo = mid; else hi = mid;
    }
    const [a, x, y] = piece[lo], [b, u, v] = piece[hi];
    const f = Math.max(0, Math.min(1, (at - a) / (b - a || 1)));
    return [x + (u - x) * f, y + (v - y) * f];
  }
  function betweenPieces(start, end) {
    const out = [];
    for (const piece of pieces) {
      if (piece.length < 2) continue;
      const lo = Math.max(start, piece[0][0]);
      const hi = Math.min(end, piece[piece.length - 1][0]);
      if (!(hi > lo)) continue;
      const line = [piecePoint(piece, lo)];
      for (let i = 0; i < piece.length; i++) {
        if (piece[i][0] > lo && piece[i][0] < hi) line.push([piece[i][1], piece[i][2]]);
      }
      line.push(piecePoint(piece, hi));
      out.push(line);
    }
    return out;
  }
  function between(start,end) {
    return [point(start),...segments.filter(s=>s.end>start && s.end<end).map(s=>[s.u,s.v]),point(end)];
  }
  function flagsAt(at) {
    if (!trackSpans?.length) return null;
    let lo=0, hi=trackSpans.length-1;
    while (lo<hi) {
      const mid=(lo+hi)>>>1;
      if (trackSpans[mid][3] < at) lo=mid+1;
      else hi=mid;
    }
    const flg=trackSpans[lo]?.[4] || 0;
    return {directedTrack:Boolean(flg&1),osmRouted:Boolean(flg&2)};
  }
  return {project, point, pointExtended, between, betweenPieces, pieces, length, distances, flagsAt};
}

function motionSections(path, lines) {
  const sections = [];
  const cache = new Map();
  for (const line of lines) {
    let previous = null;
    for (const [lon,lat,km,order] of line.points) {
      const key = lon + ',' + lat;
      if (!cache.has(key)) cache.set(key,path.project(lon,lat));
      const at = cache.get(key);
      if (at !== null && previous) {
        const distance = Math.abs(km-previous.km)*1000;
        const span = Math.abs(at-previous.at);
        // A detour, mileage reset, or a different parallel route invalidates this axis.
        if (distance > 0 && span > 0 && Math.abs(distance-span) < Math.min(distance*0.09,2400)) {
          const ranges=line.ranges.filter(([a,b])=>a<=previous.order && order<=b);
          const speed=ranges.length===1 ? ranges[0][2] : line.speed;
          sections.push({start:Math.min(at,previous.at), end:Math.max(at,previous.at),
            ratio:distance/span, line:{name:line.name,speed}});
        }
      }
      previous = at === null ? null : {at,km,order};
    }
  }
  return sections;
}

function isDec28EmuScheme(firstDay = '') {
  return typeof firstDay === 'string' && firstDay.replace(/-/g, '') >= '20261228';
}

function isFastTrainNumber(number, firstDay = '') {
  if (/^[GDC]/i.test(number)) return true;
  return isDec28EmuScheme(firstDay) && /^[TK]/i.test(number);
}

// Diverging turnout and throat approach cap scaled by train class and destination size.
// High-speed turnouts (No. 18) allow 80 km/h while conventional turnouts (No. 12) allow 45 km/h;
// large multi-yard hubs add longer ladder tracks and lower effective throat speed.
function approachProfile(number, scale = 0, terminal = false, firstDay = '') {
  const s = Math.max(0, Math.min(1, Number(scale) || 0));
  const dec28 = isDec28EmuScheme(firstDay);
  let speedKmh, length;
  if (/^[GC]/i.test(number) || (dec28 && /^T/i.test(number))) {
    speedKmh = 80 - 15 * s * s;
    length = 700 + 2500 * Math.pow(s, 1.5);
  } else if (/^D/i.test(number) || (dec28 && /^K/i.test(number))) {
    speedKmh = 75 - 15 * s * s;
    length = 650 + 2350 * Math.pow(s, 1.5);
  } else {
    speedKmh = 45 - 10 * s * s;
    length = 500 + 1700 * Math.pow(s, 1.5);
  }
  if (terminal) length *= 1.15;
  return {speed: speedKmh / 3.6, length};
}

function motionLeg(start, end, duration, sections, fast, approach = null) {
  if (!(duration > 0 && end > start)) return null;
  // Calibrated effective traction and normal service braking (CR400/CRH EMUs vs loco-hauled).
  const acceleration=fast ? 0.42 : 0.22;
  const b=fast ? 0.62 : 0.45;
  const parts = sections.filter(s => s.start < end && s.end > start);
  // Station and line projections can differ by a few floating-point units.
  // Keep the exact stop anchors and merge sub-millimetre interior boundaries.
  const cuts = [start];
  for (const at of parts.flatMap(s=>[s.start,s.end]).sort((x,y)=>x-y)) {
    if (at-cuts.at(-1)>=0.001 && end-at>=0.001) cuts.push(at);
  }
  cuts.push(end);
  const spans = [];
  let distance = 0, surveyed = 0;
  for (let i=1; i<cuts.length; i++) {
    const from=cuts[i-1], to=cuts[i], mid=(from+to)/2;
    const matches=parts.filter(s=>s.start<=mid && mid<s.end);
    const section=matches.length===1 ? matches[0] : null;
    const line=section?.line;
    // Broad class ceilings are model assumptions where vehicle details are absent.
    const cap=Math.min(line?.speed ?? Infinity, fast ? 350 : 200)/3.6;
    const span=(to-from)*(section?.ratio ?? 1);
    if (section) surveyed+=span;
    spans.push({from,to,span,cap,line,startDistance:distance});
    distance+=span;
  }
  const maxShelf = approach && approach.speed > 0 && approach.length > 0
    ? Math.min(approach.length, distance * 0.28) : 0;
  const fineStart = Math.max(0, distance - maxShelf - 1500);
  const nodes = [{at:start, distance:0, cap:Infinity}];
  for (const {from,to,span,cap,line,startDistance} of spans) {
    nodes.at(-1).cap=Math.min(nodes.at(-1).cap,cap);
    if (maxShelf > 0 && startDistance < fineStart && startDistance + span > fineStart) {
      const coarseSpan = fineStart - startDistance, fineSpan = span - coarseSpan;
      const midAt = from + (to - from) * (coarseSpan / span);
      const coarseSteps = Math.max(1, Math.ceil(coarseSpan / 750));
      const fineSteps = Math.max(2, Math.ceil(fineSpan / 150));
      for (let j=1;j<=coarseSteps;j++) {
        nodes.push({at:from+(midAt-from)*j/coarseSteps,distance:startDistance+coarseSpan*j/coarseSteps,cap,line});
      }
      for (let j=1;j<=fineSteps;j++) {
        nodes.push({at:midAt+(to-midAt)*j/fineSteps,distance:fineStart+fineSpan*j/fineSteps,cap,line});
      }
      continue;
    }
    const stepSize = maxShelf > 0 && startDistance >= fineStart ? 150 : 750;
    const steps = Math.max(2, Math.ceil(span / stepSize));
    for (let j=1;j<=steps;j++) {
      nodes.push({at:from+(to-from)*j/steps,distance:startDistance+span*j/steps,cap,line});
    }
  }
  // Forward traction and backward braking envelopes, including changes of ceiling
  // and the destination throat approach shelf.
  nodes[0].cap=0;
  for (let i=1;i<nodes.length;i++) {
    nodes[i].limit=nodes[i].cap;
  }
  function envelope(a, shelf=0) {
    const split=distance-shelf, vApp=approach?.speed ?? Infinity;
    let peak=0;
    for (let i=1;i<nodes.length;i++) {
      const prev=nodes[i-1], n=nodes[i];
      let limit=n.limit;
      if (shelf>0) {
        const throatCap=n.distance>=split ? vApp : Math.sqrt(vApp*vApp+2*b*(split-n.distance));
        if (throatCap<limit) limit=throatCap;
      }
      n.cap=Math.min(limit,Math.sqrt(prev.cap**2+2*a*(n.distance-prev.distance)));
    }
    nodes.at(-1).cap=0;
    for (let i=nodes.length-2;i>=0;i--) {
      const n=nodes[i], next=nodes[i+1];
      n.cap=Math.min(n.cap,Math.sqrt(next.cap**2+2*b*(next.distance-n.distance)));
      peak=Math.max(peak,n.cap);
    }
    return peak;
  }
  function travel(cruise, save=false) {
    let seconds=0, v0=0;
    for (let i=1;i<nodes.length;i++) {
      const n=nodes[i], v=Math.min(cruise,n.cap);
      seconds+=2*(n.distance-nodes[i-1].distance)/(v0+v);
      if (save) { n.v=v; n.time=seconds; }
      v0=v;
    }
    return seconds;
  }
  let lo=0, hi=envelope(acceleration,maxShelf);
  if (!(travel(hi)<=duration+1e-5)) {
    // Relax the throat crawl length first on tight timetables before raising departure traction.
    if (maxShelf>0 && travel(envelope(acceleration,0))<=duration+1e-5) {
      let minShelf=0, fullShelf=maxShelf;
      for (let i=0;i<14;i++) {
        const mid=(minShelf+fullShelf)/2;
        if (travel(envelope(acceleration,mid))>duration+1e-5) fullShelf=mid;
        else minShelf=mid;
      }
      hi=envelope(acceleration,minShelf);
    } else {
      // For a tight schedule find the gentlest feasible start up to the old cap.
      let slow=acceleration, feasible=2*acceleration;
      hi=envelope(feasible,0);
      if (!(travel(hi)<=duration+1e-5)) return null;
      for (let i=0;i<12;i++) {
        const mid=(slow+feasible)/2;
        if (travel(envelope(mid,0))>duration+1e-5) slow=mid;
        else feasible=mid;
      }
      hi=envelope(feasible,0);
    }
  }
  for (let i=0;i<45;i++) {
    const mid=(lo+hi)/2;
    if (travel(mid)>duration) lo=mid;
    else hi=mid;
  }
  nodes[0].v=nodes[0].time=0;
  travel(hi,true);
  function sample(seconds) {
    let left=1, right=nodes.length-1;
    while (left<right) {
      const mid=(left+right)>>>1;
      if (nodes[mid].time<seconds) left=mid+1;
      else right=mid;
    }
    const n=nodes[left],prev=nodes[left-1];
    const dt=Math.min(n.time-prev.time,Math.max(0,seconds-prev.time));
    const speed=prev.v+(n.v-prev.v)*dt/(n.time-prev.time);
    const f=(prev.v+speed)*dt/2/(n.distance-prev.distance);
    return {at:prev.at+(n.at-prev.at)*f,speed:speed*3.6,line:n.line};
  }
  return {sample,distance,duration,surveyed,peakKmh:hi*3.6};
}

function matchTrainPath(trip) {
  if (!trip.geometry?.length) return null;
  const path=motionPath(trip.geometry,trip.trackSpans,trip.inferredLegs);
  if (!path.length) return null;
  const distances=trip.inferredLegs ? path.distances : null;
  let previous=-1;
  const stops=trip.stops.map((stop,i)=>{
    const coord=hasPosition(stop) ? [stop.lon,stop.lat] : stop.mapPosition && fromMapCoordinates(...stop.mapPosition);
    let at=trip.stopDistances?.length===trip.stops.length ? trip.stopDistances[i] ?? null
      : trip.inferredLegs ? distances[trip.inferredLegs[i]?.[0] ?? trip.inferredLegs[i-1]?.[1]] ?? null
      : coord ? path.project(...coord,previous) : null;
    if (at===null && !trip.inferredLegs && !trip.stopDistances && hasPosition(stop) && stop.mapPosition)
      at=path.project(...fromMapCoordinates(...stop.mapPosition),previous);
    if (at!==null) previous=at;
    return {name:stop.name,at,arrival:timetableSeconds(stop.arrival),departure:timetableSeconds(stop.departure)};
  });
  return {path,stops};
}

function makeTrainMotion(trip) {
  const matched=trip.matchedPath;
  if (!matched) return null;
  const {path,stops}=matched;
  if (stops.some((s,i)=>s.arrival===null || s.departure===null || s.departure<s.arrival ||
      (i>0 && (s.arrival<stops[i-1].departure ||
       (s.arrival===stops[i-1].departure && trip.stops[i].id!==trip.stops[i-1].id))))) {
    return {path,state:()=>null,reason:'原始到发时刻存在矛盾，本班仅展示计划时刻。'};
  }
  const sections=motionSections(path,trip.motionLines || []);
  const firstDay=trip.firstDay || trip.dates?.[0] || '';
  const legs=stops.slice(1).map((stop,i)=>{
    if (trip.inferredLegs && !trip.inferredLegs[i]) return null;
    const from=stops[i];
    if ([stop.at,from.at,stop.arrival,from.departure].includes(null)) return null;
    const number=trip.stops[i]?.trainNumber || trip.number;
    const approach=approachProfile(number,trip.stops[i+1]?.scale,i+1===stops.length-1,firstDay);
    return motionLeg(from.at,stop.at,stop.arrival-from.departure,sections,isFastTrainNumber(number,firstDay),approach);
  });
  function state(seconds) {
    for (let i=0;i<stops.length;i++) {
      const stop=stops[i];
      if (stop.arrival!==null && seconds>=stop.arrival && seconds<stop.departure && stop.at!==null)
        return {at:stop.at,speed:0,legStart:stops[i-1]?.at ?? stop.at,legEnd:stop.at,label:'停靠 · '+stop.name};
      const next=stops[i+1],leg=legs[i];
      if (leg && seconds>=stop.departure && seconds<next.arrival)
        return {...leg.sample(seconds-stop.departure),leg,legStart:stop.at,legEnd:next.at,label:stop.name+' → '+next.name};
    }
    return null;
  }
  return {path,state};
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    peerDistance,
    motionPath,
    motionSections,
    isDec28EmuScheme,
    isFastTrainNumber,
    approachProfile,
    motionLeg,
    matchTrainPath,
    makeTrainMotion
  };
}
