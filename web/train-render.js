'use strict';

const trainClasses = {
  G: ['高速动车（高G）', '#bf2949'],
  T: ['高速特快（高T）', '#d9531e'],
  K: ['高速快速（高K）', '#1d70b8'],
  D: ['动车 / 动集', '#2e5090'],
  C: ['城际', '#008476'],
  S: ['市郊', '#59801d'],
  Z: ['普速 160 km/h 级', '#513580'],
  N: ['普速 140 km/h 级', '#a05b13'],
  V: ['普速 120 km/h 级', '#765142'],
  Y: ['旅游', '#a53684']
};
const selectedTrainScale = 1.5;
const ordinaryTrainColor = '#536170';

function activeRunNumber(run, sec) {
  const changes = run?.numberChanges;
  if (!changes?.length || !Number.isFinite(sec)) return run?.number || '';
  let current = run.number;
  for (let i = 0; i < changes.length; i++) {
    if (sec >= changes[i][0]) current = changes[i][1];
  }
  return current;
}

function trainClassStyle(sprite=false, parked=false) {
  const value=color=>sprite ? trainBodyIcon(color, parked) : color;
  const expression=['match',['get','prefix']];
  for (const [prefix,[,color]] of Object.entries(trainClasses)) expression.push(prefix,value(color));
  expression.push(value(ordinaryTrainColor));
  return expression;
}

function trainBodyIcon(color, parked=false) {
  const id='train-body-'+color.slice(1)+(parked ? '-parked' : '');
  if (map.hasImage(id)) return id;
  const canvas=document.createElement('canvas');
  const ratio=3, width=14, length=11;
  canvas.width=width*ratio;
  canvas.height=length*ratio;
  const ctx=canvas.getContext('2d');
  ctx.scale(ratio,ratio);
  ctx.beginPath();
  ctx.roundRect(0.5,0.5,width-1,length-1,2);
  ctx.fillStyle=color;
  ctx.fill();
  ctx.strokeStyle=parked ? '#ffd166' : 'white';
  ctx.lineWidth=parked ? 1.35 : 1;
  ctx.stroke();
  if (parked) {
    // Boarding indicator bars distinguish platform-stopped consists from moving chevrons.
    ctx.strokeStyle='rgba(255,244,204,0.9)';
    ctx.lineWidth=1.15;
    ctx.lineCap='round';
    ctx.beginPath();
    ctx.moveTo(4.2,3.5);
    ctx.lineTo(9.8,3.5);
    ctx.moveTo(4.2,7.5);
    ctx.lineTo(9.8,7.5);
    ctx.stroke();
  } else {
    // The sprite points north. Map rotation aligns the tips with the train's path.
    ctx.beginPath();
    ctx.moveTo(3,7.5);
    ctx.lineTo(width/2,3.2);
    ctx.lineTo(width-3,7.5);
    ctx.lineWidth=1.4;
    ctx.lineJoin='round';
    ctx.stroke();
  }
  map.addImage(id,ctx.getImageData(0,0,canvas.width,canvas.height),{pixelRatio:ratio});
  return id;
}

function samplePieceGeo(piece,at) {
  let lo=0, hi=piece.length-1;
  while (lo+1<hi) {
    const mid=(lo+hi)>>>1;
    if (piece[mid][0]<=at) lo=mid; else hi=mid;
  }
  const [a,x,y]=piece[lo], [b,u,v]=piece[hi];
  const f=Math.max(0,Math.min(1,(at-a)/(b-a||1)));
  return {geo:[x+(u-x)*f,y+(v-y)*f],i:lo};
}

function indexedTrackPoint(path,at) {
  const {geo,i}=samplePieceGeo(path,at);
  return {coord:toMapCoordinates(geo),i};
}

function extendedTrackPoint(path,at) {
  if (path.length>=2 && at<path[0][0]) {
    const [a,x,y]=path[0],[b,u,v]=path[1];
    const f=(at-a)/(b-a||1);
    return toMapCoordinates([x+(u-x)*f,y+(v-y)*f]);
  }
  if (path.length>=2 && at>path[path.length-1][0]) {
    const [a,x,y]=path[path.length-2],[b,u,v]=path[path.length-1];
    const f=(at-a)/(b-a||1);
    return toMapCoordinates([x+(u-x)*f,y+(v-y)*f]);
  }
  return indexedTrackPoint(path,at).coord;
}

function geoDistM(a,b) {
  const cosLat=Math.max(0.15,Math.cos(((a[1]+b[1])*0.5)*Math.PI/180));
  return 111320*Math.hypot((b[0]-a[0])*cosLat,b[1]-a[1]);
}

function bearingDeltaDeg(a,b) {
  const d=Math.abs(a-b)%360;
  return d>180 ? 360-d : d;
}

function selectTrackPiece(pieces,at,legStart=-Infinity,legEnd=Infinity) {
  if (!pieces?.length) return null;
  if (pieces.length===1) return pieces[0];
  const hasStart=Number.isFinite(legStart);
  const hasEnd=Number.isFinite(legEnd);
  const legLen=hasStart && hasEnd ? Math.max(0,legEnd-legStart) : Infinity;
  const snapTol=Math.min(250,legLen*0.25);

  // When a departure anchor sits just before a disjoint track seam, bind
  // directly to the departing piece from t=t_dep to avoid a post-departure hop.
  if (hasStart && at>=legStart-0.5) {
    for (let k=0; k<pieces.length; k++) {
      const p=pieces[k];
      const p0=p[0][0], p1=p[p.length-1][0];
      if (p0>=at && p0<=legEnd && p1>p0 && p0-legStart<=snapTol) {
        const prev=k>0 ? pieces[k-1] : null;
        if (!prev || prev[prev.length-1][0]<at ||
            (prev[0][0]<legStart-1 && Math.abs(prev[prev.length-1][0]-p0)<=1)) {
          return p;
        }
      }
    }
  }

  // Symmetrically, when an arrival anchor sits just past a seam, keep the
  // arriving piece right up to t=t_arr.
  if (hasEnd && at<=legEnd+0.5) {
    for (let k=pieces.length-1; k>=0; k--) {
      const p=pieces[k];
      const p0=p[0][0], p1=p[p.length-1][0];
      if (p1<=at && p1>=legStart && p1>p0 && legEnd-p1<=snapTol) {
        const next=k+1<pieces.length ? pieces[k+1] : null;
        if (!next || next[0][0]>at ||
            (next[next.length-1][0]>legEnd+1 && Math.abs(next[0][0]-p1)<=1)) {
          return p;
        }
      }
    }
  }

  const hits=[];
  for (const p of pieces) {
    if (p[0][0]<=at && at<=p[p.length-1][0]) hits.push(p);
  }
  if (hits.length===1) return hits[0];
  if (hits.length>1) {
    if (hasEnd && Math.abs(at-legEnd)<1) return hits[0];
    return hits[hits.length-1];
  }

  let best=pieces[0], bestDist=Infinity;
  for (const p of pieces) {
    const p0=p[0][0], p1=p[p.length-1][0];
    const dist=Math.max(p0-at,at-p1,0);
    if (dist<bestDist) { bestDist=dist; best=p; }
  }
  return best;
}

function pieceEndTangent(piece,at,domainStart,domainEnd,forward) {
  const origin=samplePieceGeo(piece,at).geo;
  const probe=Math.min(18,domainEnd-domainStart);
  if (probe>1e-6) {
    const target=samplePieceGeo(piece,forward ? at+probe : at-probe).geo;
    const dist=geoDistM(origin,target);
    if (dist>1e-3) {
      return forward
        ? [(target[0]-origin[0])/dist,(target[1]-origin[1])/dist]
        : [(origin[0]-target[0])/dist,(origin[1]-target[1])/dist];
    }
  }
  if (forward) {
    for (let k=1; k<piece.length; k++) {
      const dist=geoDistM(origin,[piece[k][1],piece[k][2]]);
      if (dist>1e-3) return [(piece[k][1]-origin[0])/dist,(piece[k][2]-origin[1])/dist];
    }
  } else {
    for (let k=piece.length-2; k>=0; k--) {
      const dist=geoDistM([piece[k][1],piece[k][2]],origin);
      if (dist>1e-3) return [(origin[0]-piece[k][1])/dist,(origin[1]-piece[k][2])/dist];
    }
  }
  return [0,0];
}

// Evaluate a piecewise-continuous track strictly inside the active piece and
// current leg [legStart, legEnd], with exact C^1 tangent extrapolation beyond
// either endpoint so carriages and bearings never cross disjoint seams or reversals.
function boundedPieceCurve(pieces,at,legStart=-Infinity,legEnd=Infinity) {
  const piece=selectTrackPiece(pieces,at,legStart,legEnd);
  if (!piece || piece.length<2) {
    const fallback=piece?.[0] ? toMapCoordinates([piece[0][1],piece[0][2]]) : [0,0];
    const fn=()=>fallback;
    fn.piece=piece;
    return fn;
  }
  const p0=piece[0][0], p1=piece[piece.length-1][0];
  let domainStart=Number.isFinite(legStart) ? Math.max(p0,legStart) : p0;
  let domainEnd=Number.isFinite(legEnd) ? Math.min(p1,legEnd) : p1;
  if (domainEnd-domainStart<0.5) {
    domainStart=p0;
    domainEnd=p1;
  }
  const startGeo=samplePieceGeo(piece,domainStart).geo;
  const endGeo=samplePieceGeo(piece,domainEnd).geo;
  const startTan=pieceEndTangent(piece,domainStart,domainStart,domainEnd,true);
  const endTan=pieceEndTangent(piece,domainEnd,domainStart,domainEnd,false);
  const curve=s=>{
    if (s<domainStart) {
      const delta=s-domainStart;
      return toMapCoordinates([startGeo[0]+startTan[0]*delta,startGeo[1]+startTan[1]*delta]);
    }
    if (s>domainEnd) {
      const delta=s-domainEnd;
      return toMapCoordinates([endGeo[0]+endTan[0]*delta,endGeo[1]+endTan[1]*delta]);
    }
    return toMapCoordinates(samplePieceGeo(piece,s).geo);
  };
  curve.piece=piece;
  curve.domainStart=domainStart;
  curve.domainEnd=domainEnd;
  return curve;
}

// Both the area map and the selected run sample the same offline display leg.
function displayMotion(leg,t) {
  const duration=leg.end-leg.start, elapsed=t-leg.start;
  if (elapsed<0 || elapsed>=duration) return null;
  const pieces=leg.pieces || (leg.path?.length ? [leg.path] : []);
  if (!pieces.length) return null;
  const ramp=Math.min(60,duration/4), left=duration-elapsed;
  const length=leg.length ?? pieces.at(-1).at(-1)[0], cruise=length/(duration-ramp);
  const at=elapsed<ramp ? cruise*elapsed*elapsed/(2*ramp)
    : left<ramp ? length-cruise*left*left/(2*ramp) : cruise*(elapsed-ramp/2);
  return {at,speed:3.6*cruise*Math.min(1,elapsed/ramp,left/ramp),display:leg,
    coord:boundedPieceCurve(pieces,at,0,length)};
}

function trainViewport() {
  const box=map.getBounds(), canvas=map.getCanvas();
  const west=box.getWest(), east=box.getEast(), south=box.getSouth(), north=box.getNorth();
  // Keep tails, labels and trains approaching the edge inside the draw buffer.
  const dx=(east-west)*96/Math.max(1,canvas.clientWidth);
  const dy=(north-south)*96/Math.max(1,canvas.clientHeight);
  return ([x,y])=>x>=west-dx && x<=east+dx && y>=south-dy && y<=north+dy;
}

// Align the first metres of a departure with a nearby single-line station icon.
// Skip multi-yard hubs (>28 m offset) so trains never slide sideways across platforms.
function platformExit(pointAt,start,station,at) {
  if (!station || at-start>5000) return pointAt;
  const p=pointAt(start), dx=station[0]-p[0], dy=station[1]-p[1];
  const offsetM=111200*Math.hypot(dx*Math.cos(p[1]*Math.PI/180),dy);
  if (offsetM>28 || offsetM<0.5) return pointAt;
  const blend=Math.max(180,offsetM*6);
  if (at-start>blend+1500) return pointAt;
  return s=>{
    const q=pointAt(s);
    const u=Math.max(0,Math.min(1,(s-start)/blend));
    const f=1-u*u*(3-2*u);
    return [q[0]+f*dx,q[1]+f*dy];
  };
}

// China Railway left-hand running: offset single-centerline trajectories 2.5 m left
// (half of 5.0 m HSR double-track spacing) using a 120 m symmetric chord to keep
// corners smooth. Automatically skipped once Phase 2 supplies directed OSM tracks.
const railLeftOffsetMeters=2.5;
const stationFadeSeconds=12;
const physicalTrainLengthMeters=210;
const parkedConsistMinZoom=14.5;
const parkedSameTrackLateralM=3.6;
const parkedSameTrackLongitudinalM=230;
const seamlessPlatformGapM=15;
const originBoardSeconds=120;
const terminalBoardSeconds=240;
const terminalFadeSeconds=60;

function pieceSeamGapM(pieces,at) {
  if (!pieces || pieces.length<2 || !Number.isFinite(at)) return 0;
  for (let k=1; k<pieces.length; k++) {
    const prev=pieces[k-1], next=pieces[k];
    if (!prev?.length || !next?.length) continue;
    const pEnd=prev[prev.length-1], nStart=next[0];
    if (Math.abs(pEnd[0]-at)<=2 && Math.abs(nStart[0]-at)<=2) {
      return geoDistM([pEnd[1],pEnd[2]],[nStart[1],nStart[2]]);
    }
  }
  return 0;
}

function parkedClockText(seconds) {
  const sec=Math.max(0,Math.floor(seconds));
  return String(Math.floor(sec/60)).padStart(2,'0')+':'+String(sec%60).padStart(2,'0');
}

// Prevent multiple parked consists from overlapping on the same platform track while
// still allowing parallel adjacent tracks (>= 5 m apart) to show trains side by side.
function parkedTrackConflicts(placed,coord,bearing) {
  if (!placed?.length) return false;
  const rad=(bearing || 0)*Math.PI/180;
  const fx=Math.sin(rad), fy=Math.cos(rad);
  const cosLat=Math.max(0.15,Math.cos(coord[1]*Math.PI/180));
  for (const other of placed) {
    const dx=(coord[0]-other.coord[0])*111320*cosLat;
    const dy=(coord[1]-other.coord[1])*111320;
    const along=Math.abs(dx*fx+dy*fy);
    const cross=Math.abs(dx*(-fy)+dy*fx);
    if (cross<parkedSameTrackLateralM && along<parkedSameTrackLongitudinalM) return true;
  }
  return false;
}

function usesSyntheticLeftOffset(meta) {
  if (!meta) return true;
  return !(meta.directedTrack || meta.osmRouted || meta.trackAligned);
}

function leftTrackCurve(pointAt,metaOrOffset=true) {
  const offset=typeof metaOrOffset==='number' ? metaOrOffset
    : usesSyntheticLeftOffset(typeof metaOrOffset==='object' ? metaOrOffset : null) && metaOrOffset ? railLeftOffsetMeters : 0;
  if (!offset) return pointAt;
  const halfWindow=60;
  return s=>{
    const p=pointAt(s), a=pointAt(s+halfWindow), b=pointAt(s-halfWindow);
    const cosLat=Math.max(0.15,Math.cos(p[1]*Math.PI/180));
    let tx=(a[0]-b[0])*cosLat, ty=a[1]-b[1];
    let len=Math.hypot(tx,ty);
    if (len<1e-10) {
      const a2=pointAt(s+15), b2=pointAt(s-15);
      tx=(a2[0]-b2[0])*cosLat; ty=a2[1]-b2[1];
      len=Math.hypot(tx,ty);
    }
    if (len<1e-10) return p;
    const nx=-ty/len, ny=tx/len;
    return [p[0]+(nx*offset)/(111320*cosLat), p[1]+(ny*offset)/111320];
  };
}

function trackBearingAt(pointAt,s,span=30) {
  const p=pointAt(s), a=pointAt(s+span), b=pointAt(s-span);
  const dx=(a[0]-b[0])*Math.cos(p[1]*Math.PI/180), dy=a[1]-b[1];
  if (dx===0 && dy===0) return null;
  return Math.atan2(dx,dy)*180/Math.PI;
}

function stationFadeOpacity(t,departedAt,arrivingAt) {
  const ease=u=>u*u*(3-2*u);
  let opacity=1;
  if (Number.isFinite(departedAt)) {
    const since=t-departedAt;
    if (since>=0 && since<stationFadeSeconds) {
      opacity=Math.min(opacity,0.08+0.92*ease(since/stationFadeSeconds));
    }
  }
  if (Number.isFinite(arrivingAt)) {
    const until=arrivingAt-t;
    if (until>=0 && until<stationFadeSeconds) {
      opacity=Math.min(opacity,0.08+0.92*ease(until/stationFadeSeconds));
    }
  }
  return opacity;
}

function visibleTailStart() {
  // Keep full train length visible on departure; smooth opacity handles station entry/exit.
  return -Infinity;
}

function trainCarriages(head,at,pointAt,first=-Infinity,scale=1) {
  const parts=[head];
  const latitude=head.geometry.coordinates[1];
  // Base 5-car 56 px consist at wide zooms; at high zoom (z>=14) grow smoothly to
  // real ~210 m 8-car EMU length with every carriage independently sampled on the curve.
  const metresPerPx=40030228*Math.cos(latitude*Math.PI/180)/(512*2**map.getZoom()*1.014);
  const desiredPx=Math.max(56*scale,Math.min(260*scale,physicalTrainLengthMeters/metresPerPx));
  const stepPx=(desiredPx>60*scale ? 10.6 : 11.25)*scale;
  const cars=Math.max(5,Math.min(24,Math.round(desiredPx/stepPx)));
  const pitch=stepPx*metresPerPx;
  const tangentSpan=Math.max(12,pitch*0.45);
  const {id,day,state,parked,parkedConsist,prefix,opacity}=head.properties;
  for (let car=1;car<cars;car++) {
    const s=at-car*pitch;
    if (s<first) break;
    const coord=pointAt(s);
    const bearing=trackBearingAt(pointAt,s,tangentSpan) ?? head.properties.bearing;
    parts.push({type:'Feature',geometry:{type:'Point',coordinates:coord},
      properties:{car,id,day,state,parked,parkedConsist:Boolean(parkedConsist),bearing,prefix,opacity:opacity ?? 1}});
  }
  return parts;
}
