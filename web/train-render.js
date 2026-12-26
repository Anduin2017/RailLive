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

function trainClassStyle(sprite=false) {
  const value=color=>sprite ? trainBodyIcon(color) : color;
  const expression=['match',['get','prefix']];
  for (const [prefix,[,color]] of Object.entries(trainClasses)) expression.push(prefix,value(color));
  expression.push(value(ordinaryTrainColor));
  return expression;
}

function trainBodyIcon(color) {
  const id='train-body-'+color.slice(1);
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
  ctx.strokeStyle='white';
  ctx.lineWidth=1;
  ctx.stroke();
  // The sprite points north. Map rotation aligns the tips with the train's path.
  ctx.beginPath();
  ctx.moveTo(3,7.5);
  ctx.lineTo(width/2,3.2);
  ctx.lineTo(width-3,7.5);
  ctx.lineWidth=1.4;
  ctx.lineJoin='round';
  ctx.stroke();
  map.addImage(id,ctx.getImageData(0,0,canvas.width,canvas.height),{pixelRatio:ratio});
  return id;
}

function indexedTrackPoint(path,at) {
  let i=0,j=path.length-1;
  while (i+1<j) {
    const mid=(i+j)>>>1;
    if (path[mid][0]<=at) i=mid; else j=mid;
  }
  const [a,x,y]=path[i],[b,u,v]=path[j];
  const f=Math.max(0,Math.min(1,(at-a)/(b-a||1)));
  return {coord:toMapCoordinates([x+(u-x)*f,y+(v-y)*f]),i};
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

// Both the area map and the selected run sample the same offline display leg.
function displayMotion(leg,t) {
  const duration=leg.end-leg.start, elapsed=t-leg.start;
  if (elapsed<0 || elapsed>=duration) return null;
  const ramp=Math.min(60,duration/4), left=duration-elapsed;
  const length=leg.length ?? leg.path.at(-1)[0], cruise=length/(duration-ramp);
  const at=elapsed<ramp ? cruise*elapsed*elapsed/(2*ramp)
    : left<ramp ? length-cruise*left*left/(2*ramp) : cruise*(elapsed-ramp/2);
  return {at,speed:3.6*cruise*Math.min(1,elapsed/ramp,left/ramp),display:leg,
    coord:s=>extendedTrackPoint(leg.path,s)};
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

function usesSyntheticLeftOffset(meta) {
  if (!meta) return true;
  return !(meta.directedTrack || meta.osmRouted || meta.trackAligned);
}

function geoDistM(a,b) {
  const cosLat=Math.max(0.15,Math.cos(((a[1]+b[1])*0.5)*Math.PI/180));
  return 111320*Math.hypot((b[0]-a[0])*cosLat,b[1]-a[1]);
}

function bearingDeltaDeg(a,b) {
  const d=Math.abs(a-b)%360;
  return d>180 ? 360-d : d;
}

// Evaluate a tangent chord at s without bridging across a disjoint track seam.
function safeChord(pointAt,s,span,limit) {
  const p=pointAt(s), a=pointAt(s+span), b=pointAt(s-span);
  const fwdOk=geoDistM(p,a)<=limit, bwdOk=geoDistM(p,b)<=limit;
  if (fwdOk && bwdOk) return [b,a,p];
  if (fwdOk) return [p,a,p];
  if (bwdOk) return [b,p,p];
  return null;
}

function leftTrackCurve(pointAt,metaOrOffset=true) {
  const offset=typeof metaOrOffset==='number' ? metaOrOffset
    : usesSyntheticLeftOffset(typeof metaOrOffset==='object' ? metaOrOffset : null) && metaOrOffset ? railLeftOffsetMeters : 0;
  if (!offset) return pointAt;
  const halfWindow=60;
  return s=>{
    let chord=safeChord(pointAt,s,halfWindow,Math.max(80,halfWindow*2.2));
    if (!chord) return pointAt(s);
    let [from,to,p]=chord;
    const cosLat=Math.max(0.15,Math.cos(p[1]*Math.PI/180));
    let tx=(to[0]-from[0])*cosLat, ty=to[1]-from[1];
    let len=Math.hypot(tx,ty);
    if (len<1e-10) {
      chord=safeChord(pointAt,s,15,40);
      if (!chord) return p;
      [from,to,p]=chord;
      tx=(to[0]-from[0])*cosLat; ty=to[1]-from[1];
      len=Math.hypot(tx,ty);
    }
    if (len<1e-10) return p;
    const nx=-ty/len, ny=tx/len;
    return [p[0]+(nx*offset)/(111320*cosLat), p[1]+(ny*offset)/111320];
  };
}

function trackBearingAt(pointAt,s,span=30) {
  const chord=safeChord(pointAt,s,span,Math.max(35,span*2.2));
  if (!chord) return null;
  const [from,to,p]=chord;
  const dx=(to[0]-from[0])*Math.cos(p[1]*Math.PI/180), dy=to[1]-from[1];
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
  const jumpLimit=Math.max(30,pitch*2.2);
  const {id,day,state,parked,prefix,opacity}=head.properties;
  let prevCoord=head.geometry.coordinates;
  let prevBearing=head.properties.bearing;
  let extrapolate=null;
  const startExtrapolate=()=>{
    const cosLat=Math.max(0.15,Math.cos(prevCoord[1]*Math.PI/180));
    let dx,dy,bearing=prevBearing;
    if (parts.length>=2) {
      const ahead=parts[parts.length-2].geometry.coordinates;
      dx=prevCoord[0]-ahead[0];
      dy=prevCoord[1]-ahead[1];
    } else {
      const look=Math.max(12,pitch);
      const ahead=pointAt(at+look);
      if (geoDistM(prevCoord,ahead)<=Math.max(30,look*2.2)) {
        dx=prevCoord[0]-ahead[0];
        dy=prevCoord[1]-ahead[1];
        if (dx || dy) bearing=Math.atan2(-dx*cosLat,-dy)*180/Math.PI;
      } else {
        const rad=(prevBearing ?? 0)*Math.PI/180;
        dx=-Math.sin(rad)/(111320*cosLat);
        dy=-Math.cos(rad)/111320;
      }
    }
    const normM=111320*Math.hypot(dx*cosLat,dy);
    if (normM<1e-6) return null;
    const stepScale=pitch/normM;
    return {stepLon:dx*stepScale,stepLat:dy*stepScale,bearing};
  };
  for (let car=1;car<cars;car++) {
    const s=at-car*pitch;
    if (s<first) break;
    let coord,bearing;
    if (extrapolate) {
      coord=[prevCoord[0]+extrapolate.stepLon,prevCoord[1]+extrapolate.stepLat];
      bearing=extrapolate.bearing;
    } else {
      const candidate=pointAt(s);
      const stepM=geoDistM(prevCoord,candidate);
      const candBearing=trackBearingAt(pointAt,s,tangentSpan) ?? prevBearing;
      const sharpFlip=pitch<=60 && Number.isFinite(prevBearing) && Number.isFinite(candBearing)
        && bearingDeltaDeg(prevBearing,candBearing)>100;
      if (stepM>jumpLimit || sharpFlip) {
        extrapolate=startExtrapolate();
        if (!extrapolate) break;
        coord=[prevCoord[0]+extrapolate.stepLon,prevCoord[1]+extrapolate.stepLat];
        bearing=extrapolate.bearing;
      } else {
        coord=candidate;
        bearing=candBearing;
      }
    }
    parts.push({type:'Feature',geometry:{type:'Point',coordinates:coord},
      properties:{car,id,day,state,parked,bearing,prefix,opacity:opacity ?? 1}});
    prevCoord=coord;
    prevBearing=bearing;
  }
  return parts;
}
